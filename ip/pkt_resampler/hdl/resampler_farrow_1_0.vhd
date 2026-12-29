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
-- With g_channels = 2 two signals share it, for example I and Q: everything for the second one comes a clock after that for the first one.
-- Each has a window of its own, which stays as it is for at least two clocks. So there is time for more registers, which keep the wires
-- short: the result comes 2 clocks later than with one signal.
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
  generic (
    g_channels         : positive range 1 to 2 := 1;
    g_inner_width      : positive := c_inner_width;
    g_multiplier_width : positive := 27  -- see resampler_tap_1_0
  );
  port (
    i_clk    : in  std_logic;
    i_valid  : in  std_logic;  -- a clock before i_even and i_odd
    i_second : in  std_logic := '0';  -- at the same time, with g_channels = 2: it is the second signal's turn
    i_even   : in  signed(g_inner_width-1 downto 0);
    i_odd    : in  signed(g_inner_width-1 downto 0);
    i_half   : in  std_logic;
    i_nu     : in  signed(c_nu_width-1 downto 0);
    o_result : out signed(g_inner_width-1 downto 0)
  );
end entity;

architecture rtl of resampler_farrow_1_0 is

  constant c_half_step   : signed(47 downto 0) := to_signed(2**16, 48);  -- to round to the nearest
  constant c_taps        : positive := 2*c_farrow_pairs;

  type t_window is array (0 to c_taps) of signed(g_inner_width-1 downto 0);
  type t_windows is array (0 to g_channels-1) of t_window;
  signal windows         : t_windows;                -- the oldest sample in place 0
  type t_chosen is array (0 to c_taps-1) of signed(g_inner_width-1 downto 0);
  signal chosen          : t_chosen;
  -- What decides for each word of chosen, a clock before it: i_half, and that it is for the second signal
  signal choose_newer    : std_logic_vector(0 to c_taps-1);
  signal choose_second   : std_logic_vector(0 to c_taps-1);
  signal nu_chosen       : signed(c_nu_width-1 downto 0);
  signal nu              : signed(c_nu_width-1 downto 0);

  attribute keep         : string;

  type t_cascades is array (0 to c_farrow_pairs-1, 0 to c_farrow_order) of signed(47 downto 0);
  signal sum             : t_cascades;
  type t_powers is array (0 to c_farrow_order) of signed(47 downto 0);
  signal horner          : t_powers;

  attribute use_dsp      : string;

begin

  gen_windows : for number in 0 to g_channels-1 generate
    signal valid           : std_logic;
    -- A copy of it for each word of the window. A single one would need long wires to all of them.
    signal take            : std_logic_vector(0 to c_taps) := (others => '0');
    attribute keep of take : signal is "true";
  begin
    valid <= i_valid when g_channels = 1 or (i_second = '1') = (number = 1) else '0';

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        take <= (others => valid);
        for k in 0 to c_taps loop
          if take(k) = '1' then
            if k <= c_taps-2 then
              windows(number)(k) <= windows(number)(k+2);
            elsif k = c_taps-1 then
              windows(number)(k) <= i_even;
            else
              windows(number)(k) <= i_odd;
            end if;
          end if;
        end loop;
      end if;
    end process;
  end generate;

  gen_choose : if g_channels = 1 generate
    choose_newer  <= (others => i_half);
    choose_second <= (others => '0');
    nu_chosen     <= i_nu;
  else generate
    signal second          : std_logic_vector(1 to 2);
    signal newer_copies    : std_logic_vector(0 to c_taps-1);
    signal second_copies   : std_logic_vector(0 to c_taps-1);
    attribute keep of newer_copies  : signal is "true";
    attribute keep of second_copies : signal is "true";
  begin
    process (i_clk)
    begin
      if rising_edge(i_clk) then
        second        <= i_second & second(1);
        newer_copies  <= (others => i_half);
        second_copies <= (others => second(2));
        nu_chosen     <= i_nu;
      end if;
    end process;
    choose_newer  <= newer_copies;
    choose_second <= second_copies;
  end generate;

  process (i_clk)
    variable number : natural range 0 to g_channels-1;
  begin
    if rising_edge(i_clk) then
      for k in chosen'range loop
        number := 0;
        if choose_second(k) = '1' then
          number := g_channels-1;
        end if;
        chosen(k) <= windows(number)(k+1) when choose_newer(k) = '1' else windows(number)(k);
      end loop;
      nu <= nu_chosen;
    end if;
  end process;

  gen_pairs : for pair in 0 to c_farrow_pairs-1 generate
    signal before : signed(g_inner_width-1 downto 0);
    signal behind : signed(g_inner_width-1 downto 0);
  begin
    delay_before : entity dsp_coproc.resampler_delay_1_0
      generic map (g_width => g_inner_width, g_clocks => pair)
      port map (i_clk => i_clk, i_data => chosen(pair), o_data => before);
    delay_behind : entity dsp_coproc.resampler_delay_1_0
      generic map (g_width => g_inner_width, g_clocks => pair)
      port map (i_clk => i_clk, i_data => chosen(c_taps-1-pair), o_data => behind);

    gen_powers : for power in 0 to c_farrow_order generate
      signal sum_before  : signed(47 downto 0);
      signal before_here : signed(g_inner_width-1 downto 0);
      signal behind_here : signed(g_inner_width-1 downto 0);
    begin
      gen_registers : if g_channels = 1 generate
        before_here <= before;
        behind_here <= behind;
      else generate
        -- Registers for the samples in front of each cascade. They can be next to its DSPs, however far apart the cascades are.
        signal before_register : signed(g_inner_width-1 downto 0);
        signal behind_register : signed(g_inner_width-1 downto 0);
        attribute keep of before_register : signal is "true";  -- all cascades have the same ones
        attribute keep of behind_register : signal is "true";
      begin
        process (i_clk)
        begin
          if rising_edge(i_clk) then
            before_register <= before;
            behind_register <= behind;
          end if;
        end process;
        before_here <= before_register;
        behind_here <= behind_register;
      end generate;

      gen_first : if pair = 0 generate
        sum_before <= c_half_step;
      else generate
        sum_before <= sum(pair-1, power);
      end generate;

      tap : entity dsp_coproc.resampler_tap_1_0
        generic map (g_width => g_inner_width, g_coefficient => c_farrow(power, pair), g_subtract => power mod 2 = 1,
                     g_multiplier_width => g_multiplier_width)
        port map (i_clk => i_clk, i_first => before_here, i_second => behind_here, i_sum => sum_before, o_sum => sum(pair, power));
    end generate;
  end generate;

  horner(c_farrow_order) <= sum(c_farrow_pairs-1, c_farrow_order);

  gen_horner : for power in 0 to c_farrow_order-1 generate
    constant c_before   : natural := (c_farrow_order - 1 - power)*c_horner_latency;  -- clocks after the first one
    signal nu_here      : signed(c_nu_width-1 downto 0);
    -- The filters for I and for Q have the same one. Without this Vivado makes one register of the two and hands it on from
    -- DSP to DSP, which takes too long if they are not next to each other.
    attribute keep of nu_here : signal is "true";
    signal factor       : signed(g_multiplier_width-1 downto 0);
    signal nu_register  : signed(c_nu_width-1 downto 0);
    signal product      : signed(g_multiplier_width+c_nu_width-1 downto 0);
    signal sum_here     : signed(47 downto 0);
    signal result       : signed(47 downto 0);
    attribute use_dsp of result : signal is "yes";
  begin
    delay_nu : entity dsp_coproc.resampler_delay_1_0
      generic map (g_width => c_nu_width, g_clocks => g_channels - 1 + c_tap_latency + c_farrow_pairs - 1 + c_before)
      port map (i_clk => i_clk, i_data => nu, o_data => nu_here);
    delay_sum : entity dsp_coproc.resampler_delay_1_0
      generic map (g_width => 48, g_clocks => c_before + 2)
      port map (i_clk => i_clk, i_data => sum(c_farrow_pairs-1, power), o_data => sum_here);

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        factor      <= horner(power+1)(17 + g_multiplier_width - 1 downto 17);
        nu_register <= nu_here;
        product     <= factor * nu_register;
        result      <= sum_here + product;
      end if;
    end process;
    horner(power) <= result;
  end generate;

  o_result <= horner(0)(17 + g_inner_width - 1 downto 17);

end architecture;
