--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   resampler_stream_1_0
-- Description: Resampler for a stream of complex samples that never ends, and for a step that is very close to 1: it makes up
--              for an oscillator that is a little too fast or too slow. The step can change while it runs.
--
--              Result S is the value of the signal at the position P(S), counted in samples from the reset on:
--                P(0) = 17,  P(S+1) = P(S) + the step in use at result S
--              Nothing is rounded in it, ever. So from a change of the step on, P(S) = P0 + (S - S0) * step is exact to the last bit.
--
-- The filters are those of resampler_core_1_0 with narrower words, which fit into the DSPs of 7 series FPGAs. I and Q take
-- turns in them, so all goes on in slots of two clocks: the first is for I and the second for Q. In a slot there is
--   - a new sample for the filters, and the result that needs it as its last one. At a step above 1 some samples have none.
--   - or only a second result from the same samples, at a step below 1. The next sample waits for so long.
-- Everything behind that decision takes a fixed number of clocks. There is no way to stop the results.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_resampler_1_0.all;

entity resampler_stream_1_0 is
  generic (
    g_period : positive := 7680  -- a step can change at results with a number that is a multiple of it
  );
  port (
    i_clk             : in  std_logic;
    i_reset           : in  std_logic;              -- synchronous, active high

    -- Samples for each result: 8 bits for whole ones, and 56 behind the point. The first step is what is here in the first clock
    -- after the reset, and later ones have to stay while i_change is high.
    i_step            : in  unsigned(63 downto 0);
    i_change          : in  std_logic;              -- a new step waits, for the next result with a number that is a multiple of g_period
    o_changed         : out std_logic;              -- one clock: it is in use. Then i_change has to go low. Not for the first step

    -- These belong together. They only change in the clock of o_changed, and have the first step after a reset
    o_change_number   : out unsigned(63 downto 0);  -- S0: the first result with the step in use
    o_change_whole    : out unsigned(63 downto 0);  -- P0: its position, whole samples
    o_change_fraction : out unsigned(55 downto 0);  -- and the part behind the point
    o_step            : out unsigned(63 downto 0);  -- the step in use

    o_count           : out unsigned(63 downto 0);  -- results before this clock. So with o_valid it is the number of the result

    i_valid           : in  std_logic;
    o_ready           : out std_logic;              -- at most in every 2nd clock
    i_i               : in  signed(15 downto 0);
    i_q               : in  signed(15 downto 0);

    o_valid           : out std_logic;              -- never two clocks in a row
    o_new_step        : out std_logic;              -- with o_valid: this is result S0 of a change. The same as o_changed
    o_i               : out signed(15 downto 0);    -- rounded to the nearest, or the even one, and saturated
    o_q               : out signed(15 downto 0);
    o_saturated       : out std_logic               -- with o_valid
  );
end entity;

architecture rtl of resampler_stream_1_0 is

  constant c_width            : positive := 16;
  constant c_more_bits        : positive := 4;                      -- behind the point, in the filters
  constant c_filter_width     : positive := c_width + c_more_bits;
  constant c_between_width    : positive := c_filter_width + 2;     -- no signal can come out more than 2.4 times as large
  constant c_multiplier_width : positive := 25;                     -- of a DSP48E1

  -- Clocks from the first one of a slot to the results of the half-band filter, of the Farrow filter, and to the rounded one
  constant c_doubled          : positive := 1 + c_half_band_latency;
  constant c_filtered         : positive := c_doubled + c_farrow_latency + 2;
  constant c_rounded          : positive := c_filtered + 5;

  attribute max_fanout     : integer;

  -- i_reset, a clock later. This one initializes the counters, so that i_reset only goes to a few registers
  signal start             : std_logic := '1';
  attribute max_fanout of start : signal is 100;

  signal full              : std_logic := '0';                      -- there is a sample in these two
  signal waiting_i         : signed(c_width-1 downto 0);
  signal waiting_q         : signed(c_width-1 downto 0);
  signal ready             : std_logic := '0';

  signal second            : std_logic := '0';                      -- the second clock of a slot
  signal take              : std_logic;                             -- a sample goes into the filters: first clock
  signal result            : std_logic;                             -- the slot has a result: first clock
  signal second_take       : std_logic;                             -- the same in the second clock
  signal second_result     : std_logic := '0';

  -- The position of the next result. ahead: so many samples have to come before it. 0: it belongs to the newest one
  constant c_first_ahead   : positive := c_samples_before + c_samples_after + 1;
  constant c_low           : positive := c_fraction_bits/2;
  signal ahead             : unsigned(7 downto 0) := to_unsigned(c_first_ahead, 8);
  signal fraction          : unsigned(c_fraction_bits-1 downto 0);
  signal low_next          : unsigned(c_low downto 0);              -- on top what it carries
  signal step              : unsigned(63 downto 0);                 -- for the way from the next result to the one after it
  -- Whole part of the position of a result that belongs to the newest sample. Below 0 there is none
  signal whole             : signed(63 downto 0);

  signal place             : natural range 0 to g_period-1;         -- of the next result, in its period
  signal last_of_period    : std_logic := '0';                      -- the newest result was the last one of a period
  signal taken             : std_logic := '0';                      -- the step in i_step is in use or on its way
  signal new_step          : std_logic := '0';                      -- the next result is the first one with a new step
  signal second_new_step   : std_logic := '0';
  signal next_whole        : unsigned(63 downto 0);                 -- P0 of a change that is on its way through the filters
  signal next_fraction     : unsigned(c_fraction_bits-1 downto 0);

  -- What the filters do in a clock. Element k is k clocks after a slot
  type t_control is record
    take     : std_logic;
    second   : std_logic;
    result   : std_logic;
    new_step : std_logic;
  end record;
  type t_control_array is array (natural range <>) of t_control;
  signal control           : t_control_array(0 to c_rounded);
  signal control_delay     : t_control_array(1 to c_rounded) := (others => ('0', '0', '0', '0'));

  signal filter_in         : signed(c_filter_width-1 downto 0);
  signal half_and_nu       : signed(c_nu_width downto 0);
  signal half_and_nu_late  : signed(c_nu_width downto 0);
  signal even              : signed(c_between_width-1 downto 0);
  signal odd               : signed(c_between_width-1 downto 0);
  signal filtered          : signed(c_between_width-1 downto 0);
  signal rounded           : signed(c_width-1 downto 0);
  signal too_large         : std_logic;
  signal rounded_i         : signed(c_width-1 downto 0);
  signal too_large_i       : std_logic;

  signal valid             : std_logic := '0';
  signal changed           : std_logic := '0';
  signal count             : unsigned(63 downto 0);

begin

  ------------------------------------------------------------------------------
  -- Samples
  ------------------------------------------------------------------------------
  process (i_clk)
    variable full_next : std_logic;
  begin
    if rising_edge(i_clk) then
      if i_valid = '1' and ready = '1' then
        waiting_i <= i_i;
        waiting_q <= i_q;
      end if;
      full_next := (i_valid and ready) or (full and not take);
      full      <= full_next;
      ready     <= not full_next;
      if i_reset = '1' then
        full  <= '0';
        ready <= '0';
      end if;
    end if;
  end process;
  o_ready <= ready;

  ------------------------------------------------------------------------------
  -- Slots
  ------------------------------------------------------------------------------
  take   <= '1' when second = '0' and full = '1' and ahead /= 0 else '0';
  result <= '1' when second = '0' and (ahead = 0 or (full = '1' and ahead = 1)) else '0';

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      start           <= i_reset;
      second          <= take or result;
      second_take     <= take;
      second_result   <= result;
      second_new_step <= result and new_step;
      if i_reset = '1' then
        second        <= '0';
        second_result <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Positions of the results. A slot has two clocks, so each half of the fraction has one for its adder.
  ------------------------------------------------------------------------------
  process (i_clk)
    variable sum : unsigned(63-c_low+1 downto 0);
  begin
    if rising_edge(i_clk) then
      low_next <= ('0' & fraction(c_low-1 downto 0)) + ('0' & step(c_low-1 downto 0));
      -- One bit more at the lower end adds the carry without another adder
      sum      := (x"00" & fraction(fraction'high downto c_low) & '1') + (step(63 downto c_low) & low_next(c_low));
      if second_result = '1' then
        fraction <= sum(c_fraction_bits-c_low downto 1) & low_next(c_low-1 downto 0);
        ahead    <= sum(sum'high downto c_fraction_bits-c_low+1);
      elsif take = '1' and result = '0' then
        ahead    <= ahead - 1;
      end if;
      if take = '1' then
        whole <= whole + 1;
      end if;
      if start = '1' then
        fraction <= (others => '0');
        whole    <= to_signed(-1 - c_samples_after, whole'length);  -- there is no sample yet
      end if;
      if i_reset = '1' then
        ahead <= to_unsigned(c_first_ahead, ahead'length);
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Changes of the step. i_change is only looked at in one clock of a period, the second one of its last result. All that comes
  -- after it follows from what it was there. In that clock the step before is used for the last time.
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if result = '1' then
        last_of_period <= '0';
        place          <= 0;
        if place = g_period-1 then
          last_of_period <= '1';
        else
          place <= place + 1;
        end if;
        new_step <= '0';
      end if;
      if i_change = '0' then
        taken <= '0';
      end if;
      if second_result = '1' and last_of_period = '1' and i_change = '1' and taken = '0' then
        step     <= i_step;
        taken    <= '1';
        new_step <= '1';
      end if;
      if second_new_step = '1' then
        next_whole    <= unsigned(whole);
        next_fraction <= fraction;
      end if;
      if start = '1' then
        step  <= i_step;
        place <= 0;
      end if;
      if i_reset = '1' then
        taken    <= '0';
        new_step <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Filters
  ------------------------------------------------------------------------------
  control <= t_control'(take => take or (second and second_take), second => second, result => result or second_result,
                        new_step => second_new_step) & control_delay;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      control_delay <= control(0 to c_rounded-1);
      if i_reset = '1' then
        for k in control_delay'range loop
          control_delay(k).result <= '0';
        end loop;
      end if;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      filter_in <= shift_left(resize(waiting_i, c_filter_width), c_more_bits);
      if second = '1' then
        filter_in <= shift_left(resize(waiting_q, c_filter_width), c_more_bits);
      end if;
    end if;
  end process;

  half_band : entity dsp_coproc.resampler_half_band_1_0
    generic map (g_channels => 2, g_sample_width => c_filter_width, g_inner_width => c_between_width, g_multiplier_width => c_multiplier_width,
                 g_max_fanout => 50)
    port map (i_clk => i_clk, i_valid => control(1).take, i_data => filter_in, o_even => even, o_odd => odd);

  -- The upper bit of the fraction says which of two samples of the half-band filter comes before the position. The
  -- next 18 are the way from there to the next one, 0 to 2**18 - 1. nu is -2**17 to 2**17 - 1.
  -- The fraction stays the same in both clocks of a slot.
  half_and_nu <= signed(std_logic_vector'(fraction(c_fraction_bits-1) & (not fraction(c_fraction_bits-2))
                                          & std_logic_vector(fraction(c_fraction_bits-3 downto c_fraction_bits-1-c_nu_width))));

  delay_nu : entity dsp_coproc.resampler_delay_1_0
    generic map (g_width => c_nu_width + 1, g_clocks => c_doubled + 1)
    port map (i_clk => i_clk, i_data => half_and_nu, o_data => half_and_nu_late);

  farrow : entity dsp_coproc.resampler_farrow_1_0
    generic map (g_channels => 2, g_inner_width => c_between_width, g_multiplier_width => c_multiplier_width)
    port map (
      i_clk    => i_clk,
      i_valid  => control(c_doubled-1).take,
      i_second => control(c_doubled-1).second,
      i_even   => even,
      i_odd    => odd,
      i_half   => half_and_nu_late(c_nu_width),
      i_nu     => half_and_nu_late(c_nu_width-1 downto 0),
      o_result => filtered
    );

  round : entity dsp_coproc.shift_round_1_0
    generic map (g_in_width => c_between_width, g_out_width => c_width, g_base_shift => c_more_bits, g_variable => false)
    port map (i_clk => i_clk, i_data => filtered, o_data => rounded, o_saturated => too_large);

  ------------------------------------------------------------------------------
  -- Results: I waits for Q
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      rounded_i   <= rounded;
      too_large_i <= too_large;
      valid       <= control(c_rounded).result and control(c_rounded).second;
      changed     <= control(c_rounded).result and control(c_rounded).second and control(c_rounded).new_step;
      if control(c_rounded).second = '1' then
        o_i         <= rounded_i;
        o_q         <= rounded;
        o_saturated <= too_large_i or too_large;
      end if;

      if valid = '1' then
        count <= count + 1;
      end if;
      if control(c_rounded).result = '1' and control(c_rounded).new_step = '1' then
        o_change_number   <= count;
        o_change_whole    <= next_whole;
        o_change_fraction <= next_fraction;
        o_step            <= step;
      end if;
      if start = '1' then
        count             <= (others => '0');
        o_change_number   <= (others => '0');
        o_change_whole    <= to_unsigned(c_samples_before, o_change_whole'length);
        o_change_fraction <= (others => '0');
        o_step            <= i_step;
      end if;
      if i_reset = '1' then
        valid   <= '0';
        changed <= '0';
      end if;
    end if;
  end process;
  o_valid    <= valid;
  o_new_step <= changed;
  o_changed  <= changed;
  o_count    <= count;

end architecture;
