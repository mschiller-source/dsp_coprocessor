--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   channelizer_1_0
-- Description: One wide stream of samples in, up to one in every clock, and a few narrow ones out, for the
--              FPGA of a radio. Each channel of pkg_channelizer_1_0 has an oscillator, a multiplier and a
--              decimating FIR. The samples of all channels come out one after the other in blocks:
--              first those of channel 0, then those of channel 1, and so on.
--
-- All channels together have 1/c_total_decimation of the rate. With a sample in every clock one comes out in every
-- c_total_decimation-th clock, and one block follows the other without a pause. With pauses at the input there is
-- more time for a block, and g_pace can be larger: up to c_total_decimation times the clocks for each wide sample. i_fast is for
-- a clock that has pauses itself in some modes: then there is a sample in every clock again.
--
-- Everything runs from the reset on, whether somebody wants samples or not: i_run only decides if they come
-- out, always from the beginning of a block. So blocks begin at multiples of c_period wide samples, the phases of
-- the oscillators go on, and after a gap all channels are still in step.
--
-- Nothing stops when there is no sample at the input. What is on its way goes on with a valid of its own, so pauses
-- change nothing but the time at which the results come.
--
-- Result k of the FIR of a channel belongs to the time of the wide sample D*(k + 1 - c_num_dsps) - 0.5, with
-- its decimation D. So result c_num_dsps - 1 has the same time in all channels, and a block begins with it.
-- The FIR keeps each result until the next one is there, so each one needs D samples more than those it is made from.
--
-- Each channel writes into a buffer with room for two blocks. The channel with the largest decimation is the
-- last one to finish a block, and then the reading begins. By then the others have written the first few
-- samples of the next block but one over those of the block before, which have been read already.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_pkt_shell_1_0.all;
use dsp_coproc.pkg_nco_1_0.all;
use dsp_coproc.pkg_channelizer_1_0.all;

entity channelizer_1_0 is
  generic (
    g_block       : positive := 640; -- samples in each block of the channel with the largest decimation
    g_pace        : positive := c_total_decimation  -- clocks for each sample at the output
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;                      -- synchronous, active high

    -- 48 bits for each channel, channel 0 in the lowest ones: the step of its oscillator, where 2**48 is a full turn
    i_phase_steps : in  std_logic_vector(48*c_channels'length-1 downto 0) := f_phase_steps;

    i_valid       : in  std_logic := '1';               -- a sample: number 0 is the first one after the reset
    -- With i_valid: i_phase_steps are in use from this sample on. Before the first change those from the end of the reset are.
    -- If i_change has never been low, or is not connected: always those that are at the port, a clock after the sample
    i_change      : in  std_logic := '1';
    i_i           : in  std_logic_vector(15 downto 0);
    i_q           : in  std_logic_vector(15 downto 0);

    i_fast        : in  std_logic := '0';               -- high: c_total_decimation clocks for each sample, and not g_pace. Only changes in reset
    i_run         : in  std_logic;                      -- samples come out from the next block on, until it is low
    i_ready       : in  std_logic := '1';               -- low: the reading waits. At most 5 samples still come, 2 if g_pace is 5 or more
    o_valid       : out std_logic;
    o_first       : out std_logic;                      -- of a block
    o_channel     : out std_logic_vector(1 downto 0);
    o_i           : out std_logic_vector(15 downto 0);
    o_q           : out std_logic_vector(15 downto 0);
    o_saturated   : out std_logic;                      -- with o_valid: the channel has had a result that was too large
    -- One clock: the reading was too slow. Some clocks later samples are missing, or those of another block come in their place
    o_overrun     : out std_logic
  );
end entity;

architecture rtl of channelizer_1_0 is

  function f_slowest return natural is
    variable result : natural := 0;
  begin
    for k in c_channels'range loop
      if c_channels(k).decimation > c_channels(result).decimation then
        result := k;
      end if;
    end loop;
    return result;
  end function;

  constant c_slowest      : natural  := f_slowest;
  constant c_period       : positive := g_block*c_channels(c_slowest).decimation;

  function f_count(channel : natural) return positive is
  begin
    return c_period/c_channels(channel).decimation;
  end function;

  constant c_mixed_width  : positive := 24;  -- two of them added are the 25 bits of a DSP48E1

  -- With saturated on top
  subtype t_word is std_logic_vector(32 downto 0);
  type t_words is array (c_channels'range) of t_word;
  signal word             : t_words;

  signal start            : std_logic := '1';   -- the first clock after the reset
  signal running          : std_logic := '0';
  signal sample_valid     : std_logic := '0';
  signal sample_i         : signed(15 downto 0);
  signal sample_q         : signed(15 downto 0);
  -- The oscillator and the multiplier take this long
  constant c_mix_latency  : positive := c_sincos_latency + 4 + c_shift_round_latency;
  signal start_delay      : std_logic_vector(1 to c_mix_latency) := (others => '0');
  signal sample_delay     : std_logic_vector(1 to c_mix_latency) := (others => '0');
  signal keep_steps       : std_logic := '0';   -- i_change is in use

  type t_samples is array (natural range <>) of signed(15 downto 0);
  signal i_delay          : t_samples(1 to c_sincos_latency);
  signal q_delay          : t_samples(1 to c_sincos_latency);

  -- Reading
  signal block_written    : std_logic;
  signal page_written     : std_logic;
  signal written_over     : std_logic_vector(c_channels'range) := (others => '0');
  signal ready            : std_logic := '1';
  signal go_on            : std_logic;          -- the sample at this address has been read, or is read now
  signal first_pace       : natural range 0 to g_pace-1;  -- counts down from here
  signal pace             : natural range 0 to g_pace-1 := 0;
  signal reading          : std_logic := '0';
  signal page             : std_logic := '0';
  signal channel          : natural range c_channels'range := 0;
  signal address          : unsigned(15 downto 0) := (others => '0');
  signal first            : std_logic := '0';
  signal sending          : std_logic := '0';
  type t_read is record
    valid   : std_logic;
    first   : std_logic;
    channel : natural range c_channels'range;
  end record;
  type t_read_array is array (natural range <>) of t_read;
  signal read             : t_read_array(1 to 3) := (others => ('0', '0', 0));

begin

  -- Channelizer in channelizer_1_0.py says which blocks are long enough
  assert f_blocks_fit(g_block) report "g_block is too small for these channels" severity failure;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      sample_i         <= signed(i_i);
      sample_q         <= signed(i_q);
      i_delay          <= sample_i & i_delay(1 to i_delay'high-1);
      q_delay          <= sample_q & q_delay(1 to q_delay'high-1);
      sample_valid     <= i_valid;
      sample_delay     <= sample_valid & sample_delay(1 to sample_delay'high-1);
      -- For the filters it has to be a clock before the first sample, or earlier
      running          <= '1';
      start            <= not running;
      start_delay      <= start & start_delay(1 to start_delay'high-1);
      if i_reset = '1' then
        sample_valid   <= '0';
        sample_delay   <= (others => '0');
        running        <= '0';
        start          <= '0';
        start_delay    <= (others => '0');
      end if;

      if i_change = '0' then
        keep_steps     <= '1';
      end if;
    end if;
  end process;

  gen_channels : for k in c_channels'range generate
    constant c_channel     : t_channel := c_channels(k);
    constant c_count       : positive := f_count(k);
    signal phase           : t_phase := (others => '0');
    signal step            : t_phase;
    signal kept_step       : t_phase := c_channel.phase_step;
    signal cosine          : signed(c_coefficient_width-1 downto 0);
    signal sine            : signed(c_coefficient_width-1 downto 0);
    signal product_i       : signed(34 downto 0);
    signal product_q       : signed(34 downto 0);
    signal mixed_i         : signed(c_mixed_width-1 downto 0);
    signal mixed_q         : signed(c_mixed_width-1 downto 0);
    signal result_valid    : std_logic;
    signal result_i        : signed(26 downto 0);
    signal result_q        : signed(26 downto 0);
    signal result_wide     : std_logic;
    signal valid_delay     : std_logic_vector(1 to c_shift_round_latency) := (others => '0');
    signal wide_delay      : std_logic_vector(1 to c_shift_round_latency);
    signal narrow_i        : signed(15 downto 0);
    signal narrow_q        : signed(15 downto 0);
    signal saturated_i     : std_logic;
    signal saturated_q     : std_logic;
    signal write_page      : std_logic := '0';
    signal write_address   : natural range 0 to c_count-1 := c_num_dsps + 1;
    signal whole           : std_logic := '0';  -- the block that is written has a beginning
    type t_ram is array (0 to 2*c_count-1) of t_word;
    signal ram             : t_ram;
    attribute ram_style    : string;
    attribute ram_style of ram : signal is "block";
    signal ram_word        : t_word;
    signal write           : std_logic := '0';
    signal write_index     : natural range 0 to 2*c_count-1;
    signal write_word      : t_word;
    signal read_index      : natural range 0 to 2*c_count-1 := 0;
  begin

    ----------------------------------------------------------------------------
    -- Down to 0 Hz
    ----------------------------------------------------------------------------
    step <= kept_step when keep_steps = '1' else unsigned(i_phase_steps(48*k+47 downto 48*k));

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        if i_reset = '1' or (i_valid = '1' and i_change = '1') then
          kept_step <= unsigned(i_phase_steps(48*k+47 downto 48*k));
        end if;
        if sample_valid = '1' then
          phase <= phase + step;
        end if;
        if i_reset = '1' then
          phase <= (others => '0');
        end if;
      end if;
    end process;

    oscillator : entity dsp_coproc.nco_sincos_1_0
      port map (
        i_clk   => i_clk,
        i_phase => phase(phase'high downto phase'high-c_sincos_phase_width+1),
        o_i     => cosine,
        o_q     => sine
      );

    multiplier : entity dsp_coproc.complex_mult_1_0
      generic map (g_a_width => 16, g_b_width => c_coefficient_width)
      port map (
        i_clk   => i_clk,
        i_a_i   => i_delay(i_delay'high),
        i_a_q   => q_delay(q_delay'high),
        i_b_i   => cosine,
        i_b_q   => sine,
        o_p_i   => product_i,
        o_p_q   => product_q
      );

    round_mixed_i : entity dsp_coproc.shift_round_1_0
      generic map (g_in_width => 35, g_out_width => c_mixed_width, g_base_shift => 10, g_variable => false)
      port map (i_clk => i_clk, i_data => product_i, o_data => mixed_i, o_saturated => open);

    round_mixed_q : entity dsp_coproc.shift_round_1_0
      generic map (g_in_width => 35, g_out_width => c_mixed_width, g_base_shift => 10, g_variable => false)
      port map (i_clk => i_clk, i_data => product_q, o_data => mixed_q, o_saturated => open);

    ----------------------------------------------------------------------------
    -- Filter
    ----------------------------------------------------------------------------
    filter : entity dsp_coproc.fir_core_1_0
      generic map (g_num_dsps => c_num_dsps, g_data_width => c_mixed_width, g_coefficients => f_coefficients(k))
      port map (
        i_clk         => i_clk,
        i_reset       => i_reset,
        i_write       => '0',
        i_write_set   => "000",
        i_write_tap   => x"00",
        i_write_phase => x"0",
        i_write_data  => (others => '0'),
        i_set         => "000",
        i_decimation  => to_unsigned(c_channel.decimation - 1, 4),
        i_shift       => to_unsigned(c_channel.shift, 4),
        i_start       => start_delay(c_mix_latency-1),
        i_valid       => sample_delay(c_mix_latency),
        i_last        => '0',
        i_i           => mixed_i,
        i_q           => mixed_q,
        o_valid       => result_valid,
        o_last        => open,
        o_error       => open,
        o_i           => result_i,
        o_q           => result_q,
        o_saturated   => result_wide
      );

    round_result_i : entity dsp_coproc.shift_round_1_0
      generic map (g_in_width => 27, g_out_width => 16, g_base_shift => 7 - c_channel.gain, g_variable => false)
      port map (i_clk => i_clk, i_data => result_i, o_data => narrow_i, o_saturated => saturated_i);

    round_result_q : entity dsp_coproc.shift_round_1_0
      generic map (g_in_width => 27, g_out_width => 16, g_base_shift => 7 - c_channel.gain, g_variable => false)
      port map (i_clk => i_clk, i_data => result_q, o_data => narrow_q, o_saturated => saturated_q);

    ----------------------------------------------------------------------------
    -- Buffer. The first result that comes is number 2*c_num_dsps, and block 0 would have begun with c_num_dsps - 1
    ----------------------------------------------------------------------------
    process (i_clk)
    begin
      if rising_edge(i_clk) then
        valid_delay <= result_valid & valid_delay(1 to valid_delay'high-1);
        wide_delay  <= result_wide & wide_delay(1 to wide_delay'high-1);
        write       <= valid_delay(valid_delay'high);
        write_index <= write_address + c_count when write_page = '1' else write_address;
        write_word  <= (saturated_i or saturated_q or wide_delay(wide_delay'high)) & std_logic_vector(narrow_i) & std_logic_vector(narrow_q);
        if valid_delay(valid_delay'high) = '1' then
          if write_address = c_count - 1 then
            write_address <= 0;
            write_page    <= not write_page;
            whole         <= '1';
          else
            write_address <= write_address + 1;
          end if;
        end if;
        if i_reset = '1' then
          valid_delay   <= (others => '0');
          write         <= '0';
          write_address <= c_num_dsps + 1;
          write_page    <= '0';
          whole         <= '0';
        end if;
      end if;
    end process;

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        if write = '1' then
          ram(write_index) <= write_word;
        end if;
        read_index <= to_integer(address) + c_count when page = '1' and address < c_count else
                      to_integer(address) when address < c_count else 0;
        -- Only for a sample that goes out. Vivado adds this by itself if there is one clock for all, but not in clock_correction with its three
        if read(1).valid = '1' then
          ram_word <= ram(read_index);
        end if;
        word(k)    <= ram_word;
      end if;
    end process;

    -- Into the block that is read, before its sample has been read: this is one of the next block but one
    process (i_clk)
    begin
      if rising_edge(i_clk) then
        written_over(k) <= '0';
        if valid_delay(valid_delay'high) = '1' and write_page = page and reading = '1' and sending = '1' then
          if channel < k or (channel = k and (address < write_address or (address = write_address and go_on = '0'))) then
            written_over(k) <= not i_reset;
          end if;
        end if;
      end if;
    end process;

    gen_last : if k = c_slowest generate
      process (i_clk)
      begin
        if rising_edge(i_clk) then
          block_written <= '0';
          if valid_delay(valid_delay'high) = '1' and write_address = c_count - 1 then
            block_written <= whole and not i_reset;
            page_written  <= write_page;
          end if;
        end if;
      end process;
    end generate;
  end generate;

  ------------------------------------------------------------------------------
  -- All channels of a block, one after the other. With a sample in every clock block_written comes every c_period clocks,
  -- just when the block before has been read. Each sample waits for i_ready before it is read. If nobody gets the samples, it does
  -- not matter how long: the next block begins anyway.
  ------------------------------------------------------------------------------
  first_pace <= c_total_decimation - 1 when i_fast = '1' else g_pace - 1;
  go_on      <= '1' when ready = '1' or pace /= first_pace else '0';

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      ready <= i_ready;
      if go_on = '1' then
        if pace = 0 then
          first <= '0';
          if address = f_count(channel) - 1 then
            address <= (others => '0');
            if channel = c_channels'high then
              channel <= 0;
              reading <= '0';
            else
              channel <= channel + 1;
            end if;
          else
            address <= address + 1;
          end if;
          pace <= first_pace;
        else
          pace <= pace - 1;
        end if;
      end if;

      o_overrun <= (or written_over) and not i_reset;
      if block_written = '1' then
        if reading = '1' and sending = '1' and
           not (channel = c_channels'high and address = f_count(channel) - 1 and go_on = '1') then
          o_overrun <= not i_reset;
        end if;
        reading <= '1';
        page    <= page_written;
        channel <= 0;
        address <= (others => '0');
        first   <= '1';
        pace    <= first_pace;
        sending <= i_run;
      end if;
      if i_run = '0' or i_reset = '1' then
        sending <= '0';
      end if;
      if i_reset = '1' then
        reading <= '0';
      end if;

      read(1).valid   <= reading and sending and go_on when pace = first_pace else '0';
      read(1).first   <= first;
      read(1).channel <= channel;
      read(2 to 3)    <= read(1 to 2);
      -- Also what is on its way out of the memory, or it would come after a pause of 1 to 3 clocks
      if i_run = '0' or i_reset = '1' then
        for stage in read'range loop
          read(stage).valid <= '0';
        end loop;
      end if;

      -- Nobody wants a rest of a block after i_run was low
      o_valid     <= read(3).valid and i_run and not i_reset;
      o_first     <= read(3).first;
      o_channel   <= std_logic_vector(to_unsigned(read(3).channel, 2));
      o_saturated <= word(read(3).channel)(32);
      o_i         <= word(read(3).channel)(31 downto 16);
      o_q         <= word(read(3).channel)(15 downto 0);
    end if;
  end process;

end architecture;
