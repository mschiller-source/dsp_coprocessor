--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   clock_correction_path_1_0
-- Description: The path of the samples in the fast clock: resampler, or past it if the correction is off, and then the channelizer.
--
-- The resampler and the channelizer have a clock of their own each: i_clk, which can have pauses. o_resampler_on and o_channelizer_on say in which clocks
-- they have an edge, and go to the enables of two clock buffers. The samples are the same with power saving and without it:
--   - Without it both have all edges of i_clk, always: also in a reset, and also the resampler while the correction is off. So everything draws the power that
--     it draws with one clock for all. A valid says which edges have a sample, and the channelizer takes more clocks for each one that it sends.
--   - With it everything that waits for work stands still. The channelizer has an edge for each wide sample, 61.44 million in a second. For it there is a
--     sample in every clock. The resampler has one as long as there is a raw sample for it: 2 for each sample, and none if the correction is off. Both
--     have edges in the first clocks of a reset, and before its end. In a longer one they stand still.
-- All three clocks have their edges at the same time, so signals go from one to the other as within one clock. What comes from a clock with pauses stays
-- until its next edge. So it counts in the clock in which that clock is on, and not before. Without power saving that is every one.
--
-- A raw sample can have a mark: from this one on the settings count that are at the inputs. They are used from the first wide sample of the
-- next block on, that is
--   - correction off: the first raw sample with a number that is a multiple of g_period, the one with the mark or one behind it
--   - correction on: the first corrected sample with such a number, if the one before it needs the raw sample with the mark, or later ones.
-- The resampler looks at i_change in the clock in which it decides on that sample before. This can be a few clocks earlier or later from one
-- time to the next, as the samples come out of a FIFO. So one with a mark waits until all is done with those before it. Then its number alone
-- says where the settings change.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_channelizer_1_0.all;

entity clock_correction_path_1_0 is
  generic (
    g_block           : positive := 640;   -- see channelizer_1_0
    g_period          : positive := 7680;  -- wide samples in a block
    g_power_saving    : boolean  := true   -- false: it is not there, and i_clk, i_resampler_clk and i_channelizer_clk are one clock
  );
  port (
    i_clk             : in  std_logic;     -- runs all the time
    i_reset           : in  std_logic;     -- synchronous, active high

    -- i_clk, but only the edges that had the enable high before them
    i_resampler_clk   : in  std_logic;
    o_resampler_on    : out std_logic;
    i_channelizer_clk : in  std_logic;
    o_channelizer_on  : out std_logic;
    o_reset           : out std_logic;     -- for what works with i_channelizer_clk: some clocks longer than i_reset, with edges at its beginning and at its end

    -- The settings stay as they are from some clocks before the end of the reset on, and around a sample with a mark
    i_correct         : in  std_logic;     -- only changes in reset
    i_power_saving    : in  std_logic;     -- the same
    i_step            : in  std_logic_vector(63 downto 0);
    i_phase_steps     : in  std_logic_vector(48*c_channels'length-1 downto 0);

    -- Raw samples
    i_valid           : in  std_logic;
    o_ready           : out std_logic;
    i_mark            : in  std_logic;
    i_sample          : in  std_logic_vector(31 downto 0);

    o_count           : out std_logic_vector(63 downto 0);  -- wide samples that went into the channelizer

    -- One clock of i_clk: the resampler has another step. All of this stays until the next one
    o_changed         : out std_logic;
    o_change_step     : out std_logic_vector(63 downto 0);
    o_change_number   : out std_logic_vector(63 downto 0);
    o_change_whole    : out std_logic_vector(63 downto 0);
    o_change_fraction : out std_logic_vector(55 downto 0);

    -- Samples of the channels, in i_channelizer_clk
    i_go_on           : in  std_logic;     -- low: no more of them than those that are on their way, up to 5
    o_valid           : out std_logic;
    i_ready           : in  std_logic;     -- only to see if one gets lost
    o_first           : out std_logic;     -- of a block
    o_channel         : out std_logic_vector(1 downto 0);
    o_saturated       : out std_logic;
    o_step_saturated  : out std_logic;     -- with o_valid: the resampler had a result that was too large, since the sample before this one
    o_fault           : out std_logic;     -- with o_valid: something was lost before it. Stays until the reset
    o_sample          : out std_logic_vector(31 downto 0)
  );
end entity;

architecture rtl of clock_correction_path_1_0 is

  constant c_pace           : positive := 6;   -- clocks for each sample of the channelizer without power saving: enough for 200 MHz and 61.44 MSPS
  -- Clocks after a raw sample, until the resampler has decided on all results that do not need the next one. 7 are enough
  constant c_wait           : positive := 8;

  signal power_saving       : std_logic := '0';
  signal correct            : std_logic := '0';
  signal step               : std_logic_vector(63 downto 0);
  signal phase_steps        : std_logic_vector(48*c_channels'length-1 downto 0);
  signal change             : std_logic := '0';   -- step and phase_steps wait for the next block

  -- The raw sample for the resampler
  signal raw_ready          : std_logic;
  signal raw_valid          : std_logic;
  signal raw_mark           : std_logic;
  signal raw_sample         : std_logic_vector(31 downto 0);
  signal raw_taken          : std_logic;
  signal resampler_on       : std_logic;          -- its clock has an edge at the end of this clock

  signal held_for           : std_logic_vector(1 to c_wait) := (others => '0');
  signal held               : std_logic;
  signal place              : natural range 0 to g_period-1 := 0;  -- of the next raw sample in its block, without the correction
  signal mark_taken         : std_logic;

  signal resampler_reset    : std_logic := '1';
  signal resampler_in       : std_logic;
  signal resampler_ready    : std_logic;
  signal result_valid       : std_logic;
  signal result_new_step    : std_logic;
  signal result_i           : signed(15 downto 0);
  signal result_q           : signed(15 downto 0);
  signal result_saturated   : std_logic;
  signal changed            : std_logic;
  signal change_step        : unsigned(63 downto 0);
  signal change_number      : unsigned(63 downto 0);
  signal change_whole       : unsigned(63 downto 0);
  signal change_fraction    : unsigned(55 downto 0);

  -- The sample for the channelizer
  signal wide_next          : std_logic;          -- there is one in the next clock
  signal wide_valid         : std_logic := '0';
  signal wide_new_steps     : std_logic := '0';
  signal wide_i             : std_logic_vector(15 downto 0);
  signal wide_q             : std_logic_vector(15 downto 0);
  signal wide_saturated     : std_logic := '0';
  signal count              : unsigned(63 downto 0) := (others => '0');

  signal channelizer_reset  : std_logic := '1';
  signal overrun            : std_logic;
  signal valid              : std_logic;
  signal step_saturated     : std_logic := '0';
  signal fault              : std_logic := '0';

  -- Each reset goes far. Vivado must not make one register of them
  attribute keep            : string;
  attribute keep of resampler_reset   : signal is "true";
  attribute keep of channelizer_reset : signal is "true";

begin

  o_reset <= channelizer_reset;

  gen_power_saving : if g_power_saving generate
    -- Clocks with edges for all: from the start of a reset on, and behind its end. Some of the first ones are for the crossing behind the channelizer
    constant c_first              : positive := 16;
    constant c_last               : positive := 8;
    signal since_reset            : natural range 0 to c_first := 0;
    signal until_go               : natural range 0 to c_last := c_last;
    signal edges_in_reset         : std_logic;
    signal go                     : std_logic := '0';   -- samples can come
    signal sample_valid           : std_logic := '0';
    signal sample_mark            : std_logic := '0';
    signal sample                 : std_logic_vector(31 downto 0);
    -- The enables go to the clock buffers, and nothing else may keep them away from there
    signal resampler_on_register  : std_logic := '1';
    signal channelizer_on_register : std_logic := '1';
    attribute dont_touch          : string;
    attribute dont_touch of resampler_on_register   : signal is "true";
    attribute dont_touch of channelizer_on_register : signal is "true";
  begin

    ----------------------------------------------------------------------------
    -- Resets. Those of the resampler and of the channelizer last some clocks longer, with edges: they can have stood still before that
    ----------------------------------------------------------------------------
    edges_in_reset <= '1' when (i_reset = '1' and since_reset /= c_first) or (i_reset = '0' and until_go /= 0) else '0';

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        if i_reset = '1' then
          if since_reset /= c_first then
            since_reset <= since_reset + 1;
          end if;
          until_go      <= c_last;
          power_saving  <= i_power_saving;
        else
          since_reset   <= 0;
          if until_go /= 0 then
            until_go    <= until_go - 1;
          end if;
        end if;
        go                <= '1' when i_reset = '0' and until_go = 0 else '0';
        channelizer_reset <= '1' when i_reset = '1' or until_go > 1 else '0';
        resampler_reset   <= '1' when i_reset = '1' or until_go > 1 or correct = '0' else '0';
      end if;
    end process;

    ----------------------------------------------------------------------------
    -- The enables, and the raw sample for the resampler. With power saving its clock runs as long as there is one. The enables come from registers, and
    -- power_saving only changes in a reset. So a buffer sees each change of its enable in time, and gives whole pulses also when power saving comes and goes
    ----------------------------------------------------------------------------
    raw_ready        <= go and (raw_taken or not sample_valid or not correct);
    raw_valid        <= sample_valid;
    raw_mark         <= sample_mark;
    raw_sample       <= sample;
    resampler_on     <= resampler_on_register;
    o_resampler_on   <= resampler_on_register;
    o_channelizer_on <= channelizer_on_register;

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        channelizer_on_register <= not power_saving or edges_in_reset or wide_next;
        resampler_on_register   <= not power_saving or edges_in_reset;
        if go = '1' and correct = '1' then
          if raw_ready = '1' then
            sample_valid  <= i_valid;
            if i_valid = '1' then
              sample_mark <= i_mark;
              sample      <= i_sample;
            end if;
          end if;
          if raw_ready = '0' or i_valid = '1' then
            resampler_on_register <= '1';
          end if;
        end if;
        if i_reset = '1' then
          sample_valid <= '0';
        end if;
      end if;
    end process;
  else generate
    power_saving     <= '0';
    raw_ready        <= raw_taken or not correct;
    raw_valid        <= i_valid and correct;
    raw_mark         <= i_mark;
    raw_sample       <= i_sample;
    resampler_on     <= '1';
    o_resampler_on   <= '1';
    o_channelizer_on <= '1';

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        resampler_reset   <= i_reset or not correct;
        channelizer_reset <= i_reset;
      end if;
    end process;
  end generate;

  ------------------------------------------------------------------------------
  -- Raw samples
  ------------------------------------------------------------------------------
  o_ready      <= raw_ready;
  raw_taken    <= resampler_on and resampler_ready and not held;
  held         <= raw_mark and not held_for(c_wait);
  resampler_in <= raw_valid and not held;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      held_for <= (raw_valid and raw_mark) & held_for(1 to c_wait-1);
      if raw_taken = '1' then
        held_for <= (others => '0');
      end if;
      if i_reset = '1' then
        held_for <= (others => '0');
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Settings, and the samples for the channelizer
  ------------------------------------------------------------------------------
  mark_taken <= raw_taken and raw_valid and raw_mark when correct = '1' else i_valid and raw_ready and i_mark;
  wide_next  <= resampler_on and result_valid when correct = '1' else i_valid and raw_ready;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      wide_valid         <= wide_next;
      wide_new_steps     <= '0';
      wide_saturated     <= '0';
      if correct = '1' then
        wide_new_steps   <= wide_next and result_new_step;
        wide_i           <= std_logic_vector(result_i);
        wide_q           <= std_logic_vector(result_q);
        wide_saturated   <= wide_next and result_saturated;
        if resampler_on = '1' and changed = '1' then
          change         <= '0';
        end if;
      else
        wide_i           <= i_sample(31 downto 16);
        wide_q           <= i_sample(15 downto 0);
        if wide_next = '1' then
          place          <= 0 when place = g_period-1 else place + 1;
          if place = 0 then
            wide_new_steps <= change or i_mark;
            change         <= '0';
          end if;
        end if;
      end if;

      if mark_taken = '1' then
        step             <= i_step;
        phase_steps      <= i_phase_steps;
        change           <= '1' when correct = '1' or place /= 0 else '0';
      end if;

      if wide_valid = '1' then
        count            <= count + 1;
      end if;

      if i_reset = '1' then
        correct          <= i_correct;
        step             <= i_step;
        phase_steps      <= i_phase_steps;
        change           <= '0';
        place            <= 0;
        wide_valid       <= '0';
        wide_new_steps   <= '0';
        wide_saturated   <= '0';
        count            <= (others => '0');
      end if;
    end if;
  end process;
  o_count <= std_logic_vector(count);

  resampler : entity dsp_coproc.resampler_stream_1_0
    generic map (g_period => g_period)
    port map (
      i_clk             => i_resampler_clk,
      i_reset           => resampler_reset,
      i_step            => unsigned(step),
      i_change          => change,
      o_changed         => changed,
      o_change_number   => change_number,
      o_change_whole    => change_whole,
      o_change_fraction => change_fraction,
      o_step            => change_step,
      o_count           => open,
      i_valid           => resampler_in,
      o_ready           => resampler_ready,
      i_i               => signed(raw_sample(31 downto 16)),
      i_q               => signed(raw_sample(15 downto 0)),
      o_valid           => result_valid,
      o_new_step        => result_new_step,
      o_i               => result_i,
      o_q               => result_q,
      o_saturated       => result_saturated
    );
  o_changed         <= changed and resampler_on;
  o_change_step     <= std_logic_vector(change_step);
  o_change_number   <= std_logic_vector(change_number);
  o_change_whole    <= std_logic_vector(change_whole);
  o_change_fraction <= std_logic_vector(change_fraction);

  channelizer : entity dsp_coproc.channelizer_1_0
    generic map (g_block => g_block, g_pace => c_pace)
    port map (
      i_clk         => i_channelizer_clk,
      i_reset       => channelizer_reset,
      i_phase_steps => phase_steps,
      i_valid       => wide_valid,
      i_change      => wide_new_steps,
      i_i           => wide_i,
      i_q           => wide_q,
      i_fast        => power_saving,
      i_run         => '1',
      i_ready       => i_go_on,
      o_valid       => valid,
      o_first       => o_first,
      o_channel     => o_channel,
      o_i           => o_sample(31 downto 16),
      o_q           => o_sample(15 downto 0),
      o_saturated   => o_saturated,
      o_overrun     => overrun
    );

  ------------------------------------------------------------------------------
  -- What went wrong travels with the samples. o_overrun comes before the first wrong one, so nothing behind a fault is taken for good
  ------------------------------------------------------------------------------
  process (i_channelizer_clk)
  begin
    if rising_edge(i_channelizer_clk) then
      if valid = '1' then
        step_saturated <= '0';
      end if;
      if wide_saturated = '1' then
        step_saturated <= '1';
      end if;
      if overrun = '1' or (valid = '1' and i_ready = '0') then
        fault <= '1';
      end if;
      if channelizer_reset = '1' then
        step_saturated <= '0';
        fault          <= '0';
      end if;
    end if;
  end process;
  o_valid          <= valid;
  o_step_saturated <= step_saturated;
  o_fault          <= fault;

end architecture;
