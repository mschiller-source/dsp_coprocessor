--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fft_core_1_0
-- Description: Streaming FFT of 8 to 2**g_max_log2 points, one sample in each clock, forward or inverse.
--
-- Input:   Samples in their normal order. The frames of a packet follow each other directly, or each
--          one starts with the last samples of the one before, for overlap/save. The first frame then
--          starts with zeros. Zeros also fill the last frame of a packet.
-- Stages:  Radix 2**2, decimation in frequency: a multiplication after every second butterfly. A size
--          smaller than the largest one bypasses the first butterflies. Each one divides by 1, 2, 4 or 8.
-- Inverse: The same with I and Q exchanged at both ends, the second time in fft_reorder. There is no
--          factor of 1/N, but dividing by 2 in each stage has the same effect.
-- Output:  In the order of the frequency, see fft_reorder.
--
-- The stages never stop. No result of a frame leaves them before its last sample comes in, so that one
-- waits until there is memory for the frame in fft_reorder.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_pkt_shell_1_0.all;
use dsp_coproc.pkg_fft_1_0.all;

entity fft_core_1_0 is
  generic (
    g_max_log2  : positive range 4 to 13 := 13;
    -- Frames of the largest size in the output memory. 3 are needed for full speed with the largest size.
    -- With 2 the input waits some 150 clocks in every second frame of it.
    g_buffers   : positive range 2 to 8 := 3
  );
  port (
    i_clk       : in  std_logic;
    i_reset     : in  std_logic;  -- synchronous, active high
    i_start     : in  std_logic;  -- at least 4 clocks before the first sample of a packet
    i_settings  : in  t_fft_settings;  -- from 2 clocks before i_start to the last result

    -- 10 more samples can come after o_ready goes low
    i_sample    : in  t_fft_sample;
    i_last      : in  std_logic;  -- of the packet
    o_ready     : out std_logic;

    -- 6 more results can come after i_room goes low
    i_room      : in  std_logic;
    o_sample    : out t_fft_sample;
    o_last      : out std_logic;
    o_saturated : out std_logic   -- somewhere in this packet, until now
  );
end entity;

architecture rtl of fft_core_1_0 is

  constant c_fifo_log2     : positive := 5;
  constant c_history_log2  : positive := g_max_log2 - 1;
  constant c_history_latency : positive := 3;

  subtype t_index is unsigned(g_max_log2-1 downto 0);
  subtype t_history_address is unsigned(c_history_log2-1 downto 0);
  subtype t_sample_bits is std_logic_vector(2*c_data_width-1 downto 0);

  -- The reset and the start of a packet go to thousands of registers. Every unit has a copy of clear, one
  -- register behind clear_1, so they arrive some clocks later, but everywhere in the same clock. The reset
  -- comes from far away, and has a register before anything is done with it.
  signal reset_1           : std_logic := '1';
  signal clear_1           : std_logic := '1';
  signal clear             : std_logic := '1';
  attribute keep           : string;
  attribute keep of clear  : signal is "true";  -- or synthesis makes one register of all copies
  signal start             : std_logic_vector(1 to 3) := (others => '0');

  subtype t_frame_count is unsigned(g_max_log2 downto 0);           -- up to g_buffers * 2**(g_max_log2-3)
  signal inverse           : std_logic;
  signal size_less_2       : t_index;
  signal overlap           : unsigned(c_history_log2 downto 0);
  signal overlap_less_1    : t_history_address;
  signal max_frames        : t_frame_count;

  signal fifo_in           : std_logic_vector(2*c_data_width downto 0);
  signal fifo_out          : std_logic_vector(2*c_data_width downto 0);
  signal fifo_valid        : std_logic;
  signal fifo_ready        : std_logic;
  signal fifo_count        : unsigned(c_fifo_log2 downto 0);
  signal fifo_not_full     : std_logic;

  signal running           : std_logic := '0';
  signal position          : t_index;                               -- in the frame
  signal replaying         : std_logic;                             -- samples of the frame before
  signal ended             : std_logic;                             -- the last sample is in this frame
  signal at_last           : std_logic;                             -- the last position
  signal advance           : std_logic;
  signal take              : std_logic;
  signal frames_started    : unsigned(15 downto 0) := (others => '0');  -- those with their last sample in
  signal all_started       : std_logic := '0';                      -- frames_started has all of the packet
  signal frames_left       : t_frame_count := (others => '0');      -- there is memory for so many more
  signal frame_free        : std_logic := '0';
  signal frame_read        : std_logic;

  type t_history is array (0 to 2**c_history_log2-1) of t_sample_bits;
  attribute ram_style      : string;
  function f_history_style return string is
  begin
    if c_history_log2 >= 11 then
      return "ultra";
    end if;
    return "auto";
  end function;
  constant c_history_style : string := f_history_style;
  signal history_write     : t_history_address;
  signal history_read      : t_history_address;
  signal missing           : unsigned(c_history_log2 downto 0);     -- of the overlap: it is before the start of the packet
  type t_history_data is array (1 to c_history_latency) of t_sample_bits;
  signal history_data      : t_history_data;

  type t_choice is (c_zero, c_history, c_new);
  type t_choices is array (1 to c_history_latency) of t_choice;
  signal choice            : t_choices;
  type t_new_data is array (1 to c_history_latency) of t_sample_bits;
  signal new_data          : t_new_data;
  signal enter_valid       : std_logic_vector(1 to c_history_latency) := (others => '0');

  signal bypass            : std_logic_vector(g_max_log2 downto 0) := (others => '1');  -- of the stage with this delay_log2
  signal exchange          : std_logic_vector(g_max_log2-1 downto 0);
  signal stage_in          : t_fft_sample_array(0 to g_max_log2);  -- index 0: the first stage
  signal stage_saturated   : std_logic_vector(0 to g_max_log2-1);
  signal twiddle_saturated : std_logic_vector(0 to g_max_log2-1) := (others => '0');
  signal saturated         : std_logic := '0';
  signal ordered           : t_fft_sample;
  signal ordered_last      : std_logic;
  -- Or it goes into a DSP of the shell, and that is too far from the UltraRAM in front of it
  signal result            : t_fft_sample;
  attribute keep of result : signal is "true";

begin

  ------------------------------------------------------------------------------
  -- Settings
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      reset_1 <= i_reset;
      clear_1 <= reset_1 or i_start;
      clear   <= clear_1;
      start   <= i_start & start(1 to 2);  -- the clear of a reset comes later than one from just before it
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      inverse        <= i_settings.inverse;
      size_less_2    <= resize(shift_left(to_unsigned(1, g_max_log2 + 1), to_integer(i_settings.size_log2)) - 2,
                               g_max_log2);
      overlap        <= i_settings.overlap(c_history_log2 downto 0);
      overlap_less_1 <= overlap(c_history_log2-1 downto 0) - 1;
      max_frames     <= shift_left(to_unsigned(g_buffers, g_max_log2 + 1),
                                   to_integer(to_unsigned(g_max_log2, 4) - i_settings.size_log2));
      for k in 0 to g_max_log2 loop
        bypass(k) <= '1' when k >= i_settings.size_log2 else '0';
      end loop;
      for k in 0 to g_max_log2-1 loop
        exchange(k) <= i_settings.input_centered when k + 1 = i_settings.size_log2 else '0';
      end loop;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Frames: samples of the one before, new samples, and zeros after the last one
  ------------------------------------------------------------------------------
  -- I and Q change places here for an inverse transform, and not behind the slow output of the history
  process (all)
  begin
    fifo_in   <= i_last & std_logic_vector(i_sample.q) & std_logic_vector(i_sample.i);
    if inverse = '1' then
      fifo_in <= i_last & std_logic_vector(i_sample.i) & std_logic_vector(i_sample.q);
    end if;
  end process;

  fifo : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => 2*c_data_width + 1, g_depth_log2 => c_fifo_log2, g_ram_style => "distributed")
    port map (
      i_clk   => i_clk,
      i_reset => clear,
      i_data  => fifo_in,
      i_valid => i_sample.valid,
      o_ready => fifo_not_full,
      o_data  => fifo_out,
      o_valid => fifo_valid,
      i_ready => fifo_ready,
      o_count => fifo_count
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      o_ready <= '1' when fifo_count < 2**c_fifo_log2 - 12 else '0';
      assert i_sample.valid = '0' or fifo_not_full = '1' or clear = '1' report "no room for a sample" severity failure;
    end if;
  end process;

  -- One LUT each, so at_last and frame_free are registers that know it a clock before
  advance    <= running and (frame_free or not at_last) and (replaying or ended or fifo_valid);
  take       <= running and (frame_free or not at_last) and fifo_valid and not replaying and not ended;
  fifo_ready <= take;

  process (i_clk)
    variable now_ended : std_logic;
  begin
    if rising_edge(i_clk) then
      if take = '1' then
        history_write   <= history_write + 1;
        if missing /= 0 then
          missing       <= missing - 1;
        end if;
      end if;

      now_ended := ended or (take and fifo_out(fifo_out'high));
      if advance = '1' then
        -- After a new sample it is where the next frame would start
        if replaying = '1' then
          history_read  <= history_read + 1;
        else
          history_read  <= history_write - overlap_less_1;
        end if;
        ended           <= now_ended;
        position        <= position + 1;
        at_last         <= '1' when position = size_less_2 else '0';
        if position = overlap_less_1 then
          replaying     <= '0';
        end if;
        if at_last = '1' then
          position       <= (others => '0');
          replaying      <= or overlap;
          frames_started <= frames_started + 1;
          if now_ended = '1' then
            running      <= '0';
            all_started  <= '1';
          end if;
        end if;
      end if;

      if advance = '1' and at_last = '1' and frame_read = '0' then
        frames_left <= frames_left - 1;
      elsif frame_read = '1' and not (advance = '1' and at_last = '1') then
        frames_left <= frames_left + 1;
      end if;
      frame_free <= or frames_left;

      if start(3) = '1' then
        running        <= '1';
        position       <= (others => '0');
        at_last        <= '0';
        replaying      <= or overlap;
        ended          <= '0';
        history_write  <= (others => '0');
        missing        <= overlap;
        frames_started <= (others => '0');
        frames_left    <= max_frames;
      end if;
      if clear = '1' then
        running        <= '0';
        all_started    <= '0';
      end if;
    end if;
  end process;

  process (i_clk)
    variable history : t_history;  -- not a signal: large ones make a simulation slow
    attribute ram_style of history : variable is c_history_style;
  begin
    if rising_edge(i_clk) then
      history_data(1) <= history(to_integer(history_read));
      for k in 2 to c_history_latency loop
        history_data(k) <= history_data(k-1);
      end loop;
      -- While a sample waits to be taken it is written more than once, always to its own place
      if fifo_valid = '1' and replaying = '0' and ended = '0' then
        history(to_integer(history_write)) := fifo_out(t_sample_bits'range);
      end if;
    end if;
  end process;

  process (i_clk)
    variable bits : t_sample_bits;
  begin
    if rising_edge(i_clk) then
      choice(1) <= c_new;
      if replaying = '1' then
        -- Before the start of the packet there are zeros
        choice(1) <= c_zero when position < missing else c_history;
      elsif ended = '1' then
        choice(1) <= c_zero;
      end if;
      new_data(1)                      <= fifo_out(t_sample_bits'range);
      enter_valid                      <= advance & enter_valid(1 to c_history_latency-1);
      choice(2 to c_history_latency)   <= choice(1 to c_history_latency-1);
      new_data(2 to c_history_latency) <= new_data(1 to c_history_latency-1);

      case choice(c_history_latency) is
        when c_zero    => bits := (others => '0');
        when c_history => bits := history_data(c_history_latency);
        when c_new     => bits := new_data(c_history_latency);
      end case;
      stage_in(0).valid <= enter_valid(c_history_latency);
      stage_in(0).i     <= signed(bits(c_data_width-1 downto 0));
      stage_in(0).q     <= signed(bits(2*c_data_width-1 downto c_data_width));
      if clear = '1' then
        enter_valid       <= (others => '0');
        stage_in(0).valid <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Stages
  ------------------------------------------------------------------------------
  gen_stages : for k in g_max_log2-1 downto 0 generate
    constant c_stage   : natural := g_max_log2 - 1 - k;
    -- Pairs are counted from the end, so with an odd number of stages the first one is alone
    constant c_second  : boolean := k mod 2 = 0;
    constant c_paired  : boolean := c_second and k + 1 < g_max_log2;
    signal   paired    : std_logic;
    signal   butterfly : t_fft_sample;
  begin
    paired <= not bypass(k + 1);

    stage : entity dsp_coproc.fft_butterfly_1_0
      generic map (g_delay_log2 => k, g_rotate => c_paired)
      port map (
        i_clk       => i_clk,
        i_clear     => clear_1,
        i_bypass    => bypass(k),
        i_paired    => paired,
        i_exchange  => exchange(k),
        i_shift     => unsigned(i_settings.shifts(2*k + 1 downto 2*k)),
        i_sample    => stage_in(c_stage),
        o_sample    => butterfly,
        o_saturated => stage_saturated(c_stage)
      );

    gen_twiddle : if c_second and k > 0 generate
      function f_size_log2 return positive is
      begin
        if c_paired then
          return k + 2;
        end if;
        return k + 1;
      end function;
    begin
      twiddle : entity dsp_coproc.fft_twiddle_1_0
        generic map (g_size_log2 => f_size_log2, g_pair => c_paired)
        port map (
          i_clk       => i_clk,
          i_clear     => clear_1,
          i_bypass    => bypass(k),
          i_paired    => paired,
          i_sample    => butterfly,
          o_sample    => stage_in(c_stage + 1),
          o_saturated => twiddle_saturated(c_stage)
        );
    else generate
      stage_in(c_stage + 1) <= butterfly;
    end generate;
  end generate;

  ------------------------------------------------------------------------------
  -- Output
  ------------------------------------------------------------------------------
  reorder : entity dsp_coproc.fft_reorder_1_0
    generic map (g_max_log2 => g_max_log2, g_buffers => g_buffers)
    port map (
      i_clk              => i_clk,
      i_clear            => clear_1,
      i_settings         => i_settings,
      i_sample           => stage_in(g_max_log2),
      i_num_frames       => frames_started,
      i_num_frames_known => all_started,
      o_frame_read       => frame_read,
      i_room             => i_room,
      o_sample           => ordered,
      o_last             => ordered_last
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      result <= ordered;
      o_last <= ordered_last;
      if (or stage_saturated) = '1' or (or twiddle_saturated) = '1' then
        saturated <= '1';
      end if;
      if clear = '1' then
        saturated <= '0';
      end if;
      -- Nothing comes out after a reset, also not in the clocks that it takes to the stages
      if i_reset = '1' or reset_1 = '1' or clear_1 = '1' or clear = '1' then
        result.valid <= '0';
      end if;
    end if;
  end process;
  o_sample    <= result;
  o_saturated <= saturated;

end architecture;
