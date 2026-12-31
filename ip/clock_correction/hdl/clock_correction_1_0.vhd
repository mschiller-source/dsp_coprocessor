--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   clock_correction_1_0
-- Description: For the FPGA of a radio: the channelizer, with a resampler before it that makes up for an oscillator which is a bit too
--              fast or too slow. The oscillators of the channelizer correct the frequency. It has the registers of channelizer_registers,
--              and some more of its own.
--
-- With the correction switched off the raw samples go past the resampler, and all that comes out is bit for bit what channelizer_registers
-- gives, with the same times.
--
-- The samples go through a FIFO into a faster clock, as the corrected ones can be more than the radio has clocks, and through another
-- one back. Between them all goes on while the channelizer is on, whether somebody takes samples or not. The FIFOs lose nothing.
-- So the number of a raw sample is counted before the first one, and that of a sample at the output behind the second one, and nothing
-- depends on what a crossing takes. If something is lost nevertheless, the output stops.
--
-- With power saving the resampler and the channelizer have a clock only when there is something to do, see clock_correction_path. Software switches it on. Without
-- it all clocks have all edges, and the block draws the same power as one that cannot save any. That is the way after a reset. The buffers of all three clocks are
-- here. T, the PPS and the crossings have the one that always runs. A radio can use o_power_saving for what else it can save.
--
-- The .xdc files of sync_bits, sync_handshake and fifo_async have the constraints of all crossings but for i_pps.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_channelizer_1_0.all;

entity clock_correction_1_0 is
  generic (
    g_channelizer_base : natural  := 96;                      -- the first of 9 addresses
    g_base             : natural  := 112;                     -- the first of 12
    g_block            : positive := 640;                     -- see channelizer_1_0
    -- false: without power saving, one clock for all, and no buffer here. For parts and clocks where the enables of the buffers would come too late
    g_power_saving     : boolean  := true
  );
  port (
    i_radio_clk        : in  std_logic;                       -- 5 to 61.44 MHz
    i_radio_reset      : in  std_logic;                       -- synchronous, active high
    i_dsp_clk          : in  std_logic;                       -- 200 MHz, straight from the clock manager, or from a buffer. Its reset is made inside
    i_dsp_clk_on       : in  std_logic := '1';                -- for the enables of the clock buffers, so it has to be in time for them

    -- Registers, radio_clk
    i_write            : in  std_logic;
    i_write_address    : in  std_logic_vector(7 downto 0);
    i_write_data       : in  std_logic_vector(31 downto 0);
    i_read_address     : in  std_logic_vector(7 downto 0);
    o_read_data        : out std_logic_vector(63 downto 0);   -- a clock later. 0 for the addresses of others

    -- Samples, radio_clk
    i_sample           : in  std_logic_vector(31 downto 0);   -- I in the upper half, one in every clock
    i_time             : in  std_logic_vector(63 downto 0);   -- counts these clocks. Software can set it at any time
    i_pps              : in  std_logic;                       -- asynchronous
    i_run              : in  std_logic;                       -- samples come out from the next block on, until it is low
    o_on               : out std_logic;
    o_power_saving     : out std_logic;                       -- software has switched it on. Never changes while i_run is high, but in a reset
    o_valid            : out std_logic;
    o_sample           : out std_logic_vector(31 downto 0);
    o_time             : out std_logic_vector(63 downto 0)    -- of this sample: its S with the correction, or else the time as i_time counts it
  );
end entity;

architecture rtl of clock_correction_1_0 is

  component BUFGCE is
    port (
      I  : in  std_logic;
      CE : in  std_logic;
      O  : out std_logic
    );
  end component;

  function f_slowest return positive is
    variable result : positive := 1;
  begin
    for k in c_channels'range loop
      result := maximum(result, c_channels(k).decimation);
    end loop;
    return result;
  end function;

  constant c_period          : positive := g_block*f_slowest;            -- wide samples in a block
  constant c_samples         : positive := c_period/c_total_decimation;  -- of all channels in a block
  -- Clocks from the first wide sample of a block to its first sample at the output, in a channelizer that gets one in every clock:
  -- the block, the longest filter and 60 registers. That is the time which channelizer_registers has with it
  constant c_delay           : positive := c_period + c_num_dsps*f_slowest + 60;

  constant c_fifo_log2       : positive := 6;   -- the most that fifo_async can
  -- No more samples from the channelizer with so many in the FIFO. Behind that come at most those of 3 clocks and 5 more
  constant c_almost_full     : positive := 48;

  constant c_steps_width     : positive := 48*c_channels'length;

  -- radio_clk
  signal reset_path          : std_logic;
  signal radio_reset         : std_logic;       -- of the path
  signal running             : std_logic;
  signal correct             : std_logic;
  signal channelizer_on      : std_logic;
  signal power_saving        : std_logic;
  signal number              : unsigned(63 downto 0) := (others => '0');  -- N: of the raw sample in this clock
  signal mark                : std_logic;
  signal raw_valid           : std_logic;
  signal raw_ready           : std_logic;
  signal fault               : std_logic := '0';

  signal settings            : std_logic_vector(c_steps_width+65 downto 0);
  signal settings_valid      : std_logic;
  signal settings_ready      : std_logic;
  signal changed             : std_logic;
  signal change              : std_logic_vector(247 downto 0);

  signal snapshot            : std_logic;
  signal snapshot_pending    : std_logic;
  signal snapshot_s          : std_logic_vector(63 downto 0);
  signal snapshot_n          : std_logic_vector(63 downto 0);
  signal snapshot_t          : std_logic_vector(63 downto 0);
  signal pps_n               : std_logic_vector(63 downto 0);
  signal pps_t               : std_logic_vector(63 downto 0);
  signal pps_count           : std_logic_vector(34 downto 0);

  -- dsp_clk, and the same clock twice, which can have pauses. Each has a buffer, also in a simulation, so their edges come at the same time
  signal dsp_clk             : std_logic;
  signal resampler_clk       : std_logic;
  signal channelizer_clk     : std_logic;
  signal resampler_clk_on    : std_logic;
  signal channelizer_clk_on  : std_logic;
  signal channelizer_reset   : std_logic;
  signal dsp_reset           : std_logic;
  signal dsp_settings        : std_logic_vector(settings'range);
  signal dsp_raw_valid       : std_logic;
  signal dsp_raw_ready       : std_logic;
  signal dsp_raw             : std_logic_vector(32 downto 0);
  signal dsp_count           : std_logic_vector(63 downto 0);
  signal dsp_changed         : std_logic;
  signal dsp_change          : std_logic_vector(change'range);
  signal dsp_change_valid    : std_logic := '0';
  signal dsp_change_ready    : std_logic;
  signal dsp_go_on           : std_logic := '0';

  -- A sample on its way back, in both clocks
  constant c_word_width      : positive := 38;
  signal dsp_word            : std_logic_vector(c_word_width-1 downto 0);
  signal dsp_word_valid      : std_logic;
  signal dsp_word_ready      : std_logic;
  signal dsp_word_count      : unsigned(c_fifo_log2 downto 0);
  signal word                : std_logic_vector(c_word_width-1 downto 0);
  signal word_valid          : std_logic;
  alias  word_fault          : std_logic is word(37);
  alias  word_step_saturated : std_logic is word(36);
  alias  word_first          : std_logic is word(35);
  alias  word_channel        : std_logic_vector(1 downto 0) is word(34 downto 33);
  alias  word_saturated      : std_logic is word(32);

  -- Output
  signal block_time          : unsigned(63 downto 0) := (others => '0');  -- S of the first sample of the block
  signal sample_time         : unsigned(63 downto 0) := (others => '0');  -- S of the last sample that came out of the FIFO
  signal offset              : unsigned(63 downto 0) := (others => '0');  -- from S to the time without the correction
  signal sending             : std_logic := '0';                          -- a block whose first sample went out, too
  signal sample_valid        : std_logic := '0';
  signal sample              : std_logic_vector(31 downto 0);
  signal sample_channel      : std_logic_vector(1 downto 0);
  signal sample_saturated    : std_logic;
  signal valid               : std_logic := '0';
  signal saturated           : std_logic_vector(c_channels'length-1 downto 0) := (others => '0');
  signal step_saturated      : std_logic;

begin

  ------------------------------------------------------------------------------
  -- Clocks
  ------------------------------------------------------------------------------
  gen_buffers : if g_power_saving generate
    signal resampler_enable   : std_logic;
    signal channelizer_enable : std_logic;
  begin
    resampler_enable   <= resampler_clk_on and i_dsp_clk_on;
    channelizer_enable <= channelizer_clk_on and i_dsp_clk_on;

    buffer_dsp         : component BUFGCE port map (I => i_dsp_clk, CE => i_dsp_clk_on, O => dsp_clk);
    buffer_resampler   : component BUFGCE port map (I => i_dsp_clk, CE => resampler_enable, O => resampler_clk);
    buffer_channelizer : component BUFGCE port map (I => i_dsp_clk, CE => channelizer_enable, O => channelizer_clk);
  else generate
    assert i_dsp_clk_on /= '0' report "without g_power_saving i_dsp_clk_on cannot stop the clock: that is for its buffer outside" severity failure;
    dsp_clk            <= i_dsp_clk;
    resampler_clk      <= i_dsp_clk;
    channelizer_clk    <= i_dsp_clk;
  end generate;

  ------------------------------------------------------------------------------
  -- Registers, and the start of the path
  ------------------------------------------------------------------------------
  o_on                       <= channelizer_on;
  o_power_saving             <= power_saving;
  settings(settings'high-1)  <= power_saving;

  registers : entity dsp_coproc.clock_correction_registers_1_0
    generic map (
      g_channelizer_base => g_channelizer_base,
      g_base             => g_base,
      g_period           => c_period,
      g_samples          => c_samples,
      g_power_saving     => g_power_saving
    )
    port map (
      i_clk              => i_radio_clk,
      i_reset            => i_radio_reset,
      i_write            => i_write,
      i_write_address    => i_write_address,
      i_write_data       => i_write_data,
      i_read_address     => i_read_address,
      o_read_data        => o_read_data,
      i_run              => i_run,
      o_on               => channelizer_on,
      o_correct          => correct,
      o_power_saving     => power_saving,
      o_reset_path       => reset_path,
      i_path_reset       => radio_reset,
      o_running          => running,
      o_mark             => mark,
      o_settings_valid   => settings_valid,
      i_settings_ready   => settings_ready,
      o_settings_correct => settings(settings'high),
      o_settings_step    => settings(c_steps_width+63 downto c_steps_width),
      o_settings_phase   => settings(c_steps_width-1 downto 0),
      i_changed          => changed,
      i_change_step      => change(247 downto 184),
      i_change_number    => change(183 downto 120),
      i_change_whole     => change(119 downto 56),
      i_change_fraction  => change(55 downto 0),
      i_fault            => fault,
      i_saturated        => saturated,
      i_step_saturated   => step_saturated,
      o_snapshot         => snapshot,
      i_snapshot_pending => snapshot_pending,
      i_snapshot_s       => snapshot_s,
      i_snapshot_n       => snapshot_n,
      i_snapshot_t       => snapshot_t,
      i_pps_n            => pps_n,
      i_pps_t            => pps_t,
      i_pps_count        => pps_count
    );

  -- dsp_clk comes out of it first. So all is ready for raw sample 0
  resets : entity dsp_coproc.sync_reset_1_0
    port map (
      i_clk_a   => i_radio_clk,
      i_reset_a => reset_path,
      o_reset_a => radio_reset,
      i_clk_b   => dsp_clk,
      i_reset_b => '0',
      o_reset_b => dsp_reset
    );

  -- Without a reset: it also works while the path is in one
  settings_to_dsp : entity dsp_coproc.sync_handshake_1_0
    generic map (g_width => settings'length)
    port map (
      i_clk_in    => i_radio_clk,
      i_reset_in  => '0',
      i_data      => settings,
      i_valid     => settings_valid,
      o_ready     => settings_ready,
      i_clk_out   => dsp_clk,
      i_reset_out => '0',
      o_data      => dsp_settings,
      o_valid     => open
    );

  ------------------------------------------------------------------------------
  -- Raw samples
  ------------------------------------------------------------------------------
  process (i_radio_clk)
  begin
    if rising_edge(i_radio_clk) then
      number   <= number + 1;
      if running = '0' then
        number <= (others => '0');
      end if;
    end if;
  end process;

  raw_valid <= running and not fault;

  raw_to_dsp : entity dsp_coproc.fifo_async_1_0
    generic map (g_width => 33, g_depth_log2 => c_fifo_log2)
    port map (
      i_clk_in           => i_radio_clk,
      i_reset_in         => radio_reset,
      i_data(32)         => mark,
      i_data(31 downto 0) => i_sample,
      i_valid            => raw_valid,
      o_ready            => raw_ready,
      o_count            => open,
      i_clk_out          => dsp_clk,
      i_reset_out        => dsp_reset,
      o_data             => dsp_raw,
      o_valid            => dsp_raw_valid,
      i_ready            => dsp_raw_ready
    );

  ------------------------------------------------------------------------------
  -- Resampler and channelizer
  ------------------------------------------------------------------------------
  path : entity dsp_coproc.clock_correction_path_1_0
    generic map (g_block => g_block, g_period => c_period, g_power_saving => g_power_saving)
    port map (
      i_clk             => dsp_clk,
      i_reset           => dsp_reset,
      i_resampler_clk   => resampler_clk,
      o_resampler_on    => resampler_clk_on,
      i_channelizer_clk => channelizer_clk,
      o_channelizer_on  => channelizer_clk_on,
      o_reset           => channelizer_reset,
      i_correct         => dsp_settings(settings'high),
      i_power_saving    => dsp_settings(settings'high-1),
      i_step            => dsp_settings(c_steps_width+63 downto c_steps_width),
      i_phase_steps     => dsp_settings(c_steps_width-1 downto 0),
      i_valid           => dsp_raw_valid,
      o_ready           => dsp_raw_ready,
      i_mark            => dsp_raw(32),
      i_sample          => dsp_raw(31 downto 0),
      o_count           => dsp_count,
      o_changed         => dsp_changed,
      o_change_step     => dsp_change(247 downto 184),
      o_change_number   => dsp_change(183 downto 120),
      o_change_whole    => dsp_change(119 downto 56),
      o_change_fraction => dsp_change(55 downto 0),
      i_go_on           => dsp_go_on,
      o_valid           => dsp_word_valid,
      i_ready           => dsp_word_ready,
      o_fault           => dsp_word(37),
      o_step_saturated  => dsp_word(36),
      o_first           => dsp_word(35),
      o_channel         => dsp_word(34 downto 33),
      o_saturated       => dsp_word(32),
      o_sample          => dsp_word(31 downto 0)
    );

  process (dsp_clk)
  begin
    if rising_edge(dsp_clk) then
      if dsp_change_ready = '1' then
        dsp_change_valid <= '0';
      end if;
      if dsp_changed = '1' then
        dsp_change_valid <= '1';
      end if;
      if dsp_reset = '1' then
        dsp_change_valid <= '0';
      end if;
    end if;
  end process;

  process (channelizer_clk)
  begin
    if rising_edge(channelizer_clk) then
      dsp_go_on <= '1' when dsp_word_count < c_almost_full else '0';
    end if;
  end process;

  -- The software has to answer before the next change, so there is only one on its way
  change_to_radio : entity dsp_coproc.sync_handshake_1_0
    generic map (g_width => change'length)
    port map (
      i_clk_in    => dsp_clk,
      i_reset_in  => dsp_reset,
      i_data      => dsp_change,
      i_valid     => dsp_change_valid,
      o_ready     => dsp_change_ready,
      i_clk_out   => i_radio_clk,
      i_reset_out => radio_reset,
      o_data      => change,
      o_valid     => changed
    );

  ------------------------------------------------------------------------------
  -- Counters for software
  ------------------------------------------------------------------------------
  times : entity dsp_coproc.clock_correction_times_1_0
    port map (
      i_radio_clk        => i_radio_clk,
      i_radio_reset      => i_radio_reset,
      i_dsp_clk          => dsp_clk,
      i_pps              => i_pps,
      i_running          => running,
      i_number           => std_logic_vector(number),
      i_snapshot         => snapshot,
      o_snapshot_pending => snapshot_pending,
      o_snapshot_s       => snapshot_s,
      o_snapshot_n       => snapshot_n,
      o_snapshot_t       => snapshot_t,
      o_pps_n            => pps_n,
      o_pps_t            => pps_t,
      o_pps_count        => pps_count,
      i_count            => dsp_count
    );

  ------------------------------------------------------------------------------
  -- Back to the clock of the radio, which takes a sample in every clock
  ------------------------------------------------------------------------------
  samples_to_radio : entity dsp_coproc.fifo_async_1_0
    generic map (g_width => c_word_width, g_depth_log2 => c_fifo_log2)
    port map (
      i_clk_in    => channelizer_clk,
      i_reset_in  => channelizer_reset,
      i_data      => dsp_word,
      i_valid     => dsp_word_valid,
      o_ready     => dsp_word_ready,
      o_count     => dsp_word_count,
      i_clk_out   => i_radio_clk,
      i_reset_out => radio_reset,
      o_data      => word,
      o_valid     => word_valid,
      i_ready     => '1'
    );

  step_saturated <= word_valid and word_step_saturated;

  process (i_radio_clk)
  begin
    if rising_edge(i_radio_clk) then
      ------------------------------------------------------------------------
      -- Something is lost
      ------------------------------------------------------------------------
      if (raw_valid = '1' and raw_ready = '0') or (word_valid = '1' and word_fault = '1') then
        fault <= '1';
      end if;
      if (radio_reset = '1' and channelizer_on = '1') or i_radio_reset = '1' then  -- the next start
        fault <= '0';
      end if;

      ------------------------------------------------------------------------
      -- Number of the sample, and whether somebody wants it
      ------------------------------------------------------------------------
      sample_valid     <= '0';
      sample           <= word(31 downto 0);
      sample_channel   <= word_channel;
      sample_saturated <= word_saturated;
      if word_valid = '1' then
        sample_time    <= sample_time + c_total_decimation;
        if word_first = '1' then
          block_time   <= block_time + c_period;
          sample_time  <= block_time + c_period;  -- block 1 is the first one that comes
          sending      <= '1';
        end if;
        sample_valid   <= (word_first or sending) and not word_fault;
      end if;
      if radio_reset = '1' then
        block_time     <= (others => '0');
        sample_time    <= (others => '0');
      end if;
      if i_run = '0' or running = '0' or fault = '1' then
        sending        <= '0';
        sample_valid   <= '0';
      end if;

      ------------------------------------------------------------------------
      -- Time
      ------------------------------------------------------------------------
      offset           <= unsigned(i_time) - number + c_delay;
      if correct = '1' then
        offset         <= (others => '0');
      end if;
      o_time           <= std_logic_vector(sample_time + offset);
      o_sample         <= sample;
      valid            <= sample_valid and i_run and running and not fault;
      for k in saturated'range loop
        saturated(k)   <= sample_valid and i_run and running and not fault and sample_saturated when unsigned(sample_channel) = k else '0';
      end loop;
    end if;
  end process;
  o_valid <= valid;

end architecture;
