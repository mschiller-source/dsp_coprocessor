--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   resampler_core_1_0
-- Description: Resampler for complex samples. Result m is the value of the signal at the position
--                t(m) = c_samples_before + i_start_position + m * i_step
--              counted in samples of the packet, from 0 up. The last result is the last one for which the packet has all
--              samples, up to floor(t) + c_samples_after.
--
-- A half-band filter doubles the sample rate, and a Farrow filter gives the values between its samples.
--
-- position is how far the next result is ahead. Below 1 it can be worked out with the sample that has just come: the
-- fraction says where between two samples it is. With i_step >= 1 there is at most one result for each sample.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_resampler_1_0.all;

entity resampler_core_1_0 is
  port (
    i_clk            : in  std_logic;
    i_reset          : in  std_logic;             -- synchronous, active high

    -- Stable from two clocks before i_start to the last result. 8 bits for whole samples and 56 behind the point.
    i_step           : in  unsigned(63 downto 0);  -- at least 1
    i_start_position : in  unsigned(63 downto 0);

    i_start          : in  std_logic;             -- before the first sample of a packet, after o_last
    i_valid          : in  std_logic;
    i_last           : in  std_logic;             -- with i_valid
    i_i              : in  signed(c_sample_width-1 downto 0);
    i_q              : in  signed(c_sample_width-1 downto 0);

    o_valid          : out std_logic;
    o_last           : out std_logic;             -- one for each i_last
    o_error          : out std_logic;             -- with o_last: the packet was too short for a result
    o_i              : out signed(c_inner_width-1 downto 0);
    o_q              : out signed(c_inner_width-1 downto 0)
  );
end entity;

architecture rtl of resampler_core_1_0 is

  constant c_done        : positive := c_half_band_latency + c_farrow_latency;  -- a result is there

  -- One more bit, for c_samples_before + c_samples_after more
  signal position        : unsigned(c_fraction_bits + 8 downto 0);
  signal position_first  : unsigned(position'range);
  signal step_less_one   : unsigned(position'range);
  -- The position after a result is worked out in two halves. The lower one only changes with a result, always by the
  -- same step, so it is known one result ahead, with what it carries into the upper one.
  constant c_low         : positive := c_fraction_bits/2;
  signal low             : unsigned(c_low-1 downto 0);
  signal low_next        : unsigned(c_low downto 0);  -- after the next result, on top what it carries
  signal low_first_next  : unsigned(c_low downto 0);
  signal high            : unsigned(position'high downto c_low);
  signal within          : std_logic;  -- position is below 1

  -- What the pipeline does in a clock. Element k of the array is k clocks after the sample.
  type t_control is record
    valid  : std_logic;
    result : std_logic;  -- there is a result with this sample
    last   : std_logic;
  end record;
  type t_control_array is array (natural range <>) of t_control;
  signal control         : t_control_array(0 to c_done);
  signal control_delay   : t_control_array(1 to c_done) := (others => ('0', '0', '0'));

  signal half_and_nu     : signed(c_nu_width downto 0);
  signal half_and_nu_late : signed(c_nu_width downto 0);

  type t_inputs is array (0 to 1) of signed(c_sample_width-1 downto 0);
  signal input           : t_inputs;
  type t_results is array (0 to 1) of signed(c_inner_width-1 downto 0);
  signal result          : t_results;
  signal waiting         : std_logic := '0';  -- there is a result in o_i and o_q that has not been sent

begin

  ------------------------------------------------------------------------------
  -- Positions of the results
  ------------------------------------------------------------------------------
  within   <= '1' when position(position'high downto c_fraction_bits) = 0 else '0';
  position <= high & low;

  process (i_clk)
    variable sum : unsigned(high'length downto 0);
  begin
    if rising_edge(i_clk) then
      step_less_one  <= ('0' & i_step) - ('0' & to_unsigned(1, 8) & (c_fraction_bits-1 downto 0 => '0'));
      position_first <= ('0' & i_start_position)
                        + (to_unsigned(c_samples_before + c_samples_after, 9) & (c_fraction_bits-1 downto 0 => '0'));
      low_first_next <= ('0' & position_first(low'range)) + ('0' & step_less_one(low'range));
      -- After a result. Worked out in every clock, and only then chosen: before the adder there is no time for that.
      -- One bit more at the lower end adds the carry without another adder.
      sum := (high & '1') + (step_less_one(high'range) & low_next(c_low));
      if i_start = '1' then
        high     <= position_first(high'range);
        low      <= position_first(low'range);
        low_next <= low_first_next;
      elsif i_valid = '1' then
        if within = '1' then
          high     <= sum(high'length downto 1);
          low      <= low_next(low'range);
          low_next <= ('0' & low_next(low'range)) + ('0' & step_less_one(low'range));
        else
          -- One sample further, and no result
          high(position'high downto c_fraction_bits) <= high(position'high downto c_fraction_bits) - 1;
        end if;
      end if;
    end if;
  end process;

  -- The upper bit of the fraction says which of two samples of the half-band filter comes before the position. The
  -- next 18 are the way from there to the next one, 0 to 2**18 - 1. nu is -2**17 to 2**17 - 1.
  half_and_nu <= signed(std_logic_vector'(position(c_fraction_bits-1) & (not position(c_fraction_bits-2))
                                          & std_logic_vector(position(c_fraction_bits-3 downto c_fraction_bits-1-c_nu_width))));

  delay_nu : entity dsp_coproc.resampler_delay_1_0
    generic map (g_width => c_nu_width + 1, g_clocks => c_half_band_latency + 1)
    port map (i_clk => i_clk, i_data => half_and_nu, o_data => half_and_nu_late);

  control <= t_control'(valid => i_valid, result => within, last => i_last) & control_delay;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      control_delay <= control(0 to c_done-1);
      if i_reset = '1' then
        for k in 1 to c_done loop
          control_delay(k).valid <= '0';
        end loop;
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Filters, for I and for Q
  ------------------------------------------------------------------------------
  input <= (i_i, i_q);

  gen_part : for part in 0 to 1 generate
    signal even : signed(c_inner_width-1 downto 0);
    signal odd  : signed(c_inner_width-1 downto 0);
  begin
    half_band : entity dsp_coproc.resampler_half_band_1_0
      port map (i_clk => i_clk, i_valid => i_valid, i_data => input(part), o_even => even, o_odd => odd);

    farrow : entity dsp_coproc.resampler_farrow_1_0
      port map (
        i_clk    => i_clk,
        i_valid  => control(c_half_band_latency-1).valid,
        i_even   => even,
        i_odd    => odd,
        i_half   => half_and_nu_late(c_nu_width),
        i_nu     => half_and_nu_late(c_nu_width-1 downto 0),
        o_result => result(part)
      );
  end generate;

  ------------------------------------------------------------------------------
  -- Results. Each one waits in the output registers until the next one comes or the packet ends: only
  -- then it is known whether it is the last one.
  ------------------------------------------------------------------------------
  process (i_clk)
    variable have_result : std_logic;
  begin
    if rising_edge(i_clk) then
      have_result := waiting or (control(c_done).valid and control(c_done).result);
      waiting     <= have_result;
      o_valid     <= have_result and control(c_done-1).valid and control(c_done-1).result;
      o_last      <= '0';
      o_error     <= '0';
      if control(c_done).valid = '1' and control(c_done).result = '1' then
        o_i <= result(0);
        o_q <= result(1);
      end if;
      if control(c_done).valid = '1' and control(c_done).last = '1' then
        o_valid <= '1';
        o_last  <= '1';
        o_error <= not have_result;
        waiting <= '0';
      end if;
      if i_start = '1' then
        o_i <= (others => '0');
        o_q <= (others => '0');
      end if;
      if i_reset = '1' then
        o_valid <= '0';
        waiting <= '0';
      end if;
    end if;
  end process;

end architecture;
