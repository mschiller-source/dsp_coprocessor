--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   clock_correction_path_1_0
-- Description: The path of the samples in the fast clock: resampler, or past it if the correction is off, and then the channelizer.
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
    g_period          : positive := 7680   -- wide samples in a block
  );
  port (
    i_clk             : in  std_logic;
    i_reset           : in  std_logic;     -- synchronous, active high

    -- The settings stay as they are from some clocks before the end of the reset on, and around a sample with a mark
    i_correct         : in  std_logic;     -- only changes in reset
    i_step            : in  std_logic_vector(63 downto 0);
    i_phase_steps     : in  std_logic_vector(48*c_channels'length-1 downto 0);

    -- Raw samples
    i_valid           : in  std_logic;
    o_ready           : out std_logic;
    i_mark            : in  std_logic;
    i_sample          : in  std_logic_vector(31 downto 0);

    o_count           : out std_logic_vector(63 downto 0);  -- wide samples that went into the channelizer

    -- One clock: the resampler has another step. All of this stays until the next one
    o_changed         : out std_logic;
    o_change_step     : out std_logic_vector(63 downto 0);
    o_change_number   : out std_logic_vector(63 downto 0);
    o_change_whole    : out std_logic_vector(63 downto 0);
    o_change_fraction : out std_logic_vector(55 downto 0);

    -- Samples of the channels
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

  constant c_pace           : positive := 6;   -- clocks for each sample of the channelizer: enough for 200 MHz and 61.44 MSPS
  -- Clocks after a raw sample, until the resampler has decided on all results that do not need the next one. 7 are enough
  constant c_wait           : positive := 8;

  signal correct            : std_logic := '0';
  signal step               : std_logic_vector(63 downto 0);
  signal phase_steps        : std_logic_vector(48*c_channels'length-1 downto 0);
  signal change             : std_logic := '0';   -- step and phase_steps wait for the next block

  signal held_for           : std_logic_vector(1 to c_wait) := (others => '0');
  signal held               : std_logic;
  signal ready              : std_logic;
  signal place              : natural range 0 to g_period-1 := 0;  -- of the next raw sample in its block, without the correction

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

  signal wide_valid         : std_logic := '0';
  signal wide_new_steps     : std_logic := '0';
  signal wide_i             : std_logic_vector(15 downto 0);
  signal wide_q             : std_logic_vector(15 downto 0);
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

  ------------------------------------------------------------------------------
  -- Raw samples
  ------------------------------------------------------------------------------
  held         <= i_mark and not held_for(c_wait);
  resampler_in <= i_valid and correct and not held;
  ready        <= (resampler_ready and not held) or not correct;
  o_ready      <= ready;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      held_for <= (i_valid and i_mark) & held_for(1 to c_wait-1);
      if ready = '1' then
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
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      resampler_reset   <= i_reset or not correct;
      channelizer_reset <= i_reset;

      wide_valid        <= '0';
      wide_new_steps    <= '0';
      if correct = '1' then
        wide_valid      <= result_valid;
        wide_new_steps  <= result_valid and result_new_step;
        wide_i          <= std_logic_vector(result_i);
        wide_q          <= std_logic_vector(result_q);
        if changed = '1' then
          change        <= '0';
        end if;
      else
        wide_valid      <= i_valid;
        wide_i          <= i_sample(31 downto 16);
        wide_q          <= i_sample(15 downto 0);
        if i_valid = '1' then
          place         <= 0 when place = g_period-1 else place + 1;
          if place = 0 then
            wide_new_steps <= change or i_mark;
            change         <= '0';
          end if;
        end if;
      end if;

      if i_valid = '1' and ready = '1' and i_mark = '1' then
        step            <= i_step;
        phase_steps     <= i_phase_steps;
        change          <= '1' when correct = '1' or place /= 0 else '0';
      end if;

      if wide_valid = '1' then
        count           <= count + 1;
      end if;

      if i_reset = '1' then
        correct         <= i_correct;
        step            <= i_step;
        phase_steps     <= i_phase_steps;
        change          <= '0';
        place           <= 0;
        wide_valid      <= '0';
        wide_new_steps  <= '0';
        count           <= (others => '0');
      end if;
    end if;
  end process;
  o_count <= std_logic_vector(count);

  resampler : entity dsp_coproc.resampler_stream_1_0
    generic map (g_period => g_period)
    port map (
      i_clk             => i_clk,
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
      i_i               => signed(i_sample(31 downto 16)),
      i_q               => signed(i_sample(15 downto 0)),
      o_valid           => result_valid,
      o_new_step        => result_new_step,
      o_i               => result_i,
      o_q               => result_q,
      o_saturated       => result_saturated
    );
  o_changed         <= changed;
  o_change_step     <= std_logic_vector(change_step);
  o_change_number   <= std_logic_vector(change_number);
  o_change_whole    <= std_logic_vector(change_whole);
  o_change_fraction <= std_logic_vector(change_fraction);

  channelizer : entity dsp_coproc.channelizer_1_0
    generic map (g_block => g_block, g_pace => c_pace)
    port map (
      i_clk         => i_clk,
      i_reset       => channelizer_reset,
      i_phase_steps => phase_steps,
      i_valid       => wide_valid,
      i_change      => wide_new_steps,
      i_i           => wide_i,
      i_q           => wide_q,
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
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if valid = '1' then
        step_saturated <= '0';
      end if;
      if result_valid = '1' and result_saturated = '1' then
        step_saturated <= '1';
      end if;
      if overrun = '1' or (valid = '1' and i_ready = '0') then
        fault <= '1';
      end if;
      if i_reset = '1' then
        step_saturated <= '0';
        fault          <= '0';
      end if;
    end if;
  end process;
  o_valid          <= valid;
  o_step_saturated <= step_saturated;
  o_fault          <= fault;

end architecture;
