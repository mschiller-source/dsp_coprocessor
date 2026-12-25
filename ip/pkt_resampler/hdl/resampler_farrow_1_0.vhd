--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   resampler_farrow_1_0
-- Description: Farrow filter for I or Q: the value at any position between the samples of the half-band filter.
--              It goes through 8 of them, 4 on each side, with a polynomial of order 4 in the position nu.
--
--              i_even and i_odd, a clock after i_valid, are two samples more in the window of 9. One clock after them come
--                i_half  '1': the position is behind an odd sample, so the window is the newer 8 of the 9
--                i_nu    from -1, at the 4th sample, to 1, at the 5th
--              and the result comes c_farrow_latency clocks after i_even and i_odd.
--
-- For each power of nu there is a filter with constant coefficients, a cascade of 4 DSPs. Four more DSPs put the
-- powers together, the highest one first: ((((v4*nu + v3)*nu + v2)*nu + v1)*nu + v0.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_resampler_1_0.all;

entity resampler_farrow_1_0 is
  port (
    i_clk    : in  std_logic;
    i_valid  : in  std_logic;  -- a clock before i_even and i_odd
    i_even   : in  signed(c_inner_width-1 downto 0);
    i_odd    : in  signed(c_inner_width-1 downto 0);
    i_half   : in  std_logic;
    i_nu     : in  signed(c_nu_width-1 downto 0);
    o_result : out signed(c_inner_width-1 downto 0)
  );
end entity;

architecture rtl of resampler_farrow_1_0 is

  constant c_half_step   : signed(47 downto 0) := to_signed(2**16, 48);  -- to round to the nearest
  constant c_taps        : positive := 2*c_farrow_pairs;

  type t_window is array (natural range <>) of signed(c_inner_width-1 downto 0);
  signal window          : t_window(0 to c_taps);    -- the oldest sample in place 0
  signal next_window     : t_window(0 to c_taps);
  signal chosen          : t_window(0 to c_taps-1);
  signal nu              : signed(c_nu_width-1 downto 0);

  -- A copy of i_valid for each word of the window. A single one would need long wires to all of them.
  signal take            : std_logic_vector(0 to c_taps) := (others => '0');
  attribute keep         : string;
  attribute keep of take : signal is "true";

  type t_cascades is array (0 to c_farrow_pairs-1, 0 to c_farrow_order) of signed(47 downto 0);
  signal sum             : t_cascades;
  type t_powers is array (0 to c_farrow_order) of signed(47 downto 0);
  signal horner          : t_powers;

  attribute use_dsp      : string;

begin

  next_window <= window(2 to c_taps) & i_even & i_odd;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      take <= (others => i_valid);
      for k in window'range loop
        if take(k) = '1' then
          window(k) <= next_window(k);
        end if;
      end loop;
      for k in chosen'range loop
        chosen(k) <= window(k+1) when i_half = '1' else window(k);
      end loop;
      nu <= i_nu;
    end if;
  end process;

  gen_pairs : for pair in 0 to c_farrow_pairs-1 generate
    signal before : signed(c_inner_width-1 downto 0);
    signal behind : signed(c_inner_width-1 downto 0);
  begin
    delay_before : entity dsp_coproc.resampler_delay_1_0
      generic map (g_width => c_inner_width, g_clocks => pair)
      port map (i_clk => i_clk, i_data => chosen(pair), o_data => before);
    delay_behind : entity dsp_coproc.resampler_delay_1_0
      generic map (g_width => c_inner_width, g_clocks => pair)
      port map (i_clk => i_clk, i_data => chosen(c_taps-1-pair), o_data => behind);

    gen_powers : for power in 0 to c_farrow_order generate
      signal sum_before : signed(47 downto 0);
    begin
      gen_first : if pair = 0 generate
        sum_before <= c_half_step;
      else generate
        sum_before <= sum(pair-1, power);
      end generate;

      tap : entity dsp_coproc.resampler_tap_1_0
        generic map (g_width => c_inner_width, g_coefficient => c_farrow(power, pair), g_subtract => power mod 2 = 1)
        port map (i_clk => i_clk, i_first => before, i_second => behind, i_sum => sum_before, o_sum => sum(pair, power));
    end generate;
  end generate;

  horner(c_farrow_order) <= sum(c_farrow_pairs-1, c_farrow_order);

  gen_horner : for power in 0 to c_farrow_order-1 generate
    constant c_before   : natural := (c_farrow_order - 1 - power)*c_horner_latency;  -- clocks after the first one
    signal nu_here      : signed(c_nu_width-1 downto 0);
    -- The filters for I and for Q have the same one. Without this Vivado makes one register of the two and hands it on from
    -- DSP to DSP, which takes too long if they are not next to each other.
    attribute keep of nu_here : signal is "true";
    signal factor       : signed(26 downto 0);
    signal nu_register  : signed(c_nu_width-1 downto 0);
    signal product      : signed(44 downto 0);
    signal sum_here     : signed(47 downto 0);
    signal result       : signed(47 downto 0);
    attribute use_dsp of result : signal is "yes";
  begin
    delay_nu : entity dsp_coproc.resampler_delay_1_0
      generic map (g_width => c_nu_width, g_clocks => c_tap_latency + c_farrow_pairs - 1 + c_before)
      port map (i_clk => i_clk, i_data => nu, o_data => nu_here);
    delay_sum : entity dsp_coproc.resampler_delay_1_0
      generic map (g_width => 48, g_clocks => c_before + 2)
      port map (i_clk => i_clk, i_data => sum(c_farrow_pairs-1, power), o_data => sum_here);

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        factor      <= horner(power+1)(17 + 26 downto 17);
        nu_register <= nu_here;
        product     <= factor * nu_register;
        result      <= sum_here + product;
      end if;
    end process;
    horner(power) <= result;
  end generate;

  o_result <= horner(0)(17 + c_inner_width - 1 downto 17);

end architecture;
