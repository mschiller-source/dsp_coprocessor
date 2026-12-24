--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   cfar_core_1_0
-- Description: Finds the samples of a packet that are stronger than the average of the samples around
--              them by a factor, and gives 2 words for each group of them, and 2 at the end of the packet.
--
--    detection  word 0:  47:0 sample (0 = first sample of the packet)       63:56 = 1
--               word 1:  15:0 magnitude   31:16 noise level around it       63:32 phase
--    trailer    word 0:  47:0 number of detections in this packet           63:56 = 2
--               word 1:  47:0 number of samples in this packet
--
--   samples --+--> cfar_window --> cfar_threshold --> cfar_group --> FIFO --> cordic_phase --> words
--             |                                        |
--             +--> memory: I and Q ------------------->+
--
-- All of this is a pipeline that never waits. Before the FIFO cells come in only while there is room in it
-- for what they can give. Behind it a detection is taken out only while there is room for the words.
--
-- Behind the last sample of a packet come as many empty cells as the last cell under test needs.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_cfar_1_0.all;

entity cfar_core_1_0 is
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;                      -- synchronous, active high

    -- Stable from i_start to the last result
    i_cells_before : in  unsigned(8 downto 0);           -- 0 to 256
    i_cells_after  : in  unsigned(8 downto 0);           -- 0 to 256
    i_guard_before : in  unsigned(3 downto 0);           -- 0 to 8
    i_guard_after  : in  unsigned(3 downto 0);           -- 0 to 8
    i_fewest       : in  unsigned(9 downto 0);           -- 1 to 512 averaging cells must be in the packet
    i_alpha        : in  unsigned(15 downto 0);          -- 1/256 dB
    i_smallest     : in  unsigned(15 downto 0);          -- 1/256 dB, lower ones are no detections
    i_distance     : in  unsigned(15 downto 0);          -- see cfar_group_1_0
    i_chain        : in  std_logic;
    i_longest      : in  unsigned(15 downto 0);

    i_start        : in  std_logic;                      -- one clock, at least 4 clocks before the first sample
    i_valid        : in  std_logic;
    i_last         : in  std_logic;                      -- with i_valid. The next i_start comes after o_last
    i_i            : in  signed(26 downto 0);
    i_q            : in  signed(26 downto 0);
    o_ready        : out std_logic;                      -- 10 more samples can come after it goes low

    i_room         : in  std_logic;                      -- words still come for up to 40 clocks after it goes low
    o_valid        : out std_logic;
    o_last         : out std_logic;                      -- with the second word of the trailer
    o_word         : out std_logic_vector(63 downto 0)
  );
end entity;

architecture rtl of cfar_core_1_0 is

  signal start            : std_logic := '0';

  -- Cells: the samples, and the empty ones behind the last of them
  signal cells_behind     : unsigned(8 downto 0);
  signal behind_left      : unsigned(8 downto 0) := (others => '0');
  signal ready            : std_logic := '0';
  signal cell_valid       : std_logic := '0';
  signal cell_present     : std_logic;
  signal cell_last        : std_logic;
  signal cell_i           : signed(26 downto 0);
  signal cell_q           : signed(26 downto 0);

  -- Cells under test
  signal test_valid       : std_logic_vector(0 to c_threshold_latency);
  signal test_delay       : std_logic_vector(1 to c_threshold_latency) := (others => '0');
  signal power            : unsigned(c_cfar_power_width-1 downto 0);
  signal power_late       : std_logic_vector(c_cfar_power_width-1 downto 0);
  signal sum              : unsigned(c_cfar_sum_width-1 downto 0);
  signal count            : unsigned(9 downto 0);
  signal crossing         : std_logic;
  signal magnitude        : unsigned(15 downto 0);
  signal noise            : unsigned(15 downto 0);

  -- The samples wait here for their results. Between the two are at most 264 cells of the packet and
  -- those that are in the pipeline.
  subtype t_sample is std_logic_vector(54 downto 0);     -- last, Q, I
  type t_samples is array (0 to 511) of t_sample;
  signal samples          : t_samples;
  attribute ram_style     : string;
  attribute ram_style of samples : signal is "block";
  signal write_address    : unsigned(8 downto 0) := (others => '0');
  signal read_address     : unsigned(8 downto 0) := (others => '0');
  signal sample_1         : t_sample;
  signal sample_2         : t_sample;

  -- Detections
  constant c_data_width   : positive := 86;              -- noise, magnitude, Q, I
  constant c_fifo_width   : positive := 1 + 48 + c_data_width;
  constant c_fifo_log2    : positive := 6;
  signal group_data       : std_logic_vector(c_data_width-1 downto 0);
  signal found_valid      : std_logic;
  signal found_position   : unsigned(47 downto 0);
  signal found_data       : std_logic_vector(c_data_width-1 downto 0);
  signal found_end        : std_logic;                   -- one more word in the FIFO, which stands for the trailer
  signal detections       : unsigned(47 downto 0);
  signal num_samples      : unsigned(47 downto 0);
  signal fifo_write       : std_logic;
  signal fifo_not_full    : std_logic;
  signal fifo_in          : std_logic_vector(c_fifo_width-1 downto 0);
  signal fifo_out         : std_logic_vector(c_fifo_width-1 downto 0);
  signal fifo_valid       : std_logic;
  signal fifo_count       : unsigned(c_fifo_log2 downto 0);

  -- What can still come into the FIFO when its count gets to the limit: one for each sample that is in
  -- the pipeline from i_valid to the FIFO, that comes until o_ready is low, and that comes after that,
  -- and the last candidate and the trailer
  constant c_to_fifo      : positive := 1 + c_window_latency + c_threshold_latency + 2;
  constant c_margin       : positive := c_to_fifo + 1 + 10 + 2;
  constant c_limit        : integer  := 2**c_fifo_log2 - c_margin;

  -- Words
  signal room             : std_logic := '0';
  signal take             : std_logic;
  signal taken            : std_logic := '0';
  signal phase_valid      : std_logic_vector(0 to c_cordic_phase_latency);
  signal phase_delay      : std_logic_vector(1 to c_cordic_phase_latency) := (others => '0');
  signal phase            : signed(31 downto 0);
  signal waiting_in       : std_logic_vector(80 downto 0);
  signal waiting_out      : std_logic_vector(80 downto 0);  -- end, position, noise, magnitude
  signal second           : std_logic := '0';
  signal second_last      : std_logic;
  signal second_word      : std_logic_vector(63 downto 0);

begin

  assert c_limit >= 8 report "the FIFO is too small for the latencies" severity failure;
  assert c_cordic_phase_latency + 3 <= 40 report "cordic_phase_1_0 is too slow" severity failure;

  ------------------------------------------------------------------------------
  -- Cells
  ------------------------------------------------------------------------------
  o_ready <= ready;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      start        <= i_start;
      ready        <= '1' when signed('0' & fifo_count) < c_limit else '0';
      cells_behind <= i_cells_after + i_guard_after;

      cell_valid   <= i_valid;
      cell_present <= i_valid;
      cell_last    <= i_last;
      cell_i       <= i_i;
      cell_q       <= i_q;
      if i_valid = '1' and i_last = '1' then
        behind_left <= cells_behind;
      elsif behind_left /= 0 and ready = '1' then
        cell_valid  <= '1';
        behind_left <= behind_left - 1;
      end if;
      if i_reset = '1' then
        start       <= '0';
        cell_valid  <= '0';
        behind_left <= (others => '0');
      end if;
    end if;
  end process;

  window : entity dsp_coproc.cfar_window_1_0
    port map (
      i_clk          => i_clk,
      i_reset        => i_reset,
      i_cells_before => i_cells_before,
      i_cells_after  => i_cells_after,
      i_guard_before => i_guard_before,
      i_guard_after  => i_guard_after,
      i_start        => start,
      i_valid        => cell_valid,
      i_present      => cell_present,
      i_i            => cell_i,
      i_q            => cell_q,
      o_valid        => test_valid(0),
      o_power        => power,
      o_sum          => sum,
      o_count        => count
    );

  threshold : entity dsp_coproc.cfar_threshold_1_0
    port map (
      i_clk       => i_clk,
      i_fewest    => i_fewest,
      i_alpha     => i_alpha,
      i_smallest  => i_smallest,
      i_power     => power,
      i_sum       => sum,
      i_count     => count,
      o_crossing  => crossing,
      o_magnitude => magnitude,
      o_noise     => noise
    );

  wait_power : entity dsp_coproc.cfar_clocks_1_0
    generic map (g_width => c_cfar_power_width, g_clocks => c_threshold_latency)
    port map (i_clk => i_clk, i_data => std_logic_vector(power), o_data => power_late);

  test_valid(1 to c_threshold_latency) <= test_delay;
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      test_delay <= test_valid(0 to c_threshold_latency-1);
      if i_reset = '1' then
        test_delay <= (others => '0');
      end if;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if cell_valid = '1' and cell_present = '1' then
        samples(to_integer(write_address)) <= cell_last & std_logic_vector(cell_q) & std_logic_vector(cell_i);
      end if;
      sample_1 <= samples(to_integer(read_address));
      sample_2 <= sample_1;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if cell_valid = '1' and cell_present = '1' then
        write_address <= write_address + 1;
      end if;
      if test_valid(c_threshold_latency-2) = '1' then
        read_address <= read_address + 1;
      end if;
      if start = '1' then
        write_address <= (others => '0');
        read_address  <= (others => '0');
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Detections
  ------------------------------------------------------------------------------
  group_data <= std_logic_vector(noise) & std_logic_vector(magnitude) & sample_2(53 downto 0);

  group_cells : entity dsp_coproc.cfar_group_1_0
    generic map (g_data_width => c_data_width)
    port map (
      i_clk        => i_clk,
      i_reset      => i_reset,
      i_distance   => i_distance,
      i_chain      => i_chain,
      i_longest    => i_longest,
      i_start      => start,
      i_valid      => test_valid(c_threshold_latency),
      i_last       => sample_2(54),
      i_crossing   => crossing,
      i_power      => unsigned(power_late),
      i_data       => group_data,
      o_valid      => found_valid,
      o_position   => found_position,
      o_data       => found_data,
      o_end        => found_end,
      o_detections => detections,
      o_samples    => num_samples
    );

  fifo_write <= found_valid or found_end;
  fifo_in    <= found_end & std_logic_vector(found_position) & found_data;

  fifo : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => c_fifo_width, g_depth_log2 => c_fifo_log2, g_ram_style => "distributed")
    port map (
      i_clk   => i_clk,
      i_reset => i_reset,
      i_data  => fifo_in,
      i_valid => fifo_write,
      o_ready => fifo_not_full,
      o_data  => fifo_out,
      o_valid => fifo_valid,
      i_ready => take,
      o_count => fifo_count
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      assert fifo_write = '0' or fifo_not_full = '1' or i_reset = '1' report "no room for a detection" severity failure;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Words
  ------------------------------------------------------------------------------
  take <= fifo_valid and room and not taken;             -- a detection has 2 words

  phase_of_sample : entity dsp_coproc.cordic_phase_1_0
    generic map (g_width => 27)
    port map (i_clk => i_clk, i_i => signed(fifo_out(26 downto 0)), i_q => signed(fifo_out(53 downto 27)),
              o_phase => phase);

  waiting_in <= fifo_out(c_fifo_width-1 downto 54);
  wait_phase : entity dsp_coproc.cfar_clocks_1_0
    generic map (g_width => waiting_in'length, g_clocks => c_cordic_phase_latency)
    port map (i_clk => i_clk, i_data => waiting_in, o_data => waiting_out);

  phase_valid <= take & phase_delay;
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      room        <= i_room;
      taken       <= take;
      phase_delay <= phase_valid(0 to c_cordic_phase_latency-1);

      o_valid     <= '0';
      o_last      <= '0';
      second      <= '0';
      if phase_valid(c_cordic_phase_latency) = '1' then
        o_valid     <= '1';
        second      <= '1';
        second_last <= waiting_out(80);
        -- The counts do not change any more when the trailer comes
        if waiting_out(80) = '1' then
          o_word      <= x"0200" & std_logic_vector(detections);
          second_word <= x"0000" & std_logic_vector(num_samples);
        else
          o_word      <= x"0100" & waiting_out(79 downto 32);
          second_word <= std_logic_vector(phase) & waiting_out(31 downto 0);
        end if;
      elsif second = '1' then
        o_valid <= '1';
        o_last  <= second_last;
        o_word  <= second_word;
      end if;

      if i_reset = '1' then
        room        <= '0';
        taken       <= '0';
        phase_delay <= (others => '0');
        o_valid     <= '0';
        o_last      <= '0';
        second      <= '0';
      end if;
    end if;
  end process;

end architecture;
