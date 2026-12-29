--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   resampler_tap_1_0
-- Description: One DSP with all of its registers, for a pair of samples with the same constant coefficient:
--                o_sum = i_sum + (i_first + i_second) * g_coefficient       or with g_subtract
--                o_sum = i_sum + (i_first - i_second) * g_coefficient
--              i_sum comes 3 clocks after the samples, and o_sum 4.
--              The sum of the two samples has g_multiplier_width bits: 27 fit into a DSP48E2, and 25 into a DSP48E1.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity resampler_tap_1_0 is
  generic (
    g_width       : positive range 1 to 26;
    g_coefficient : integer range -2**17 to 2**17-1;
    g_subtract    : boolean;
    g_multiplier_width : positive range 2 to 27 := 27  -- more than g_width
  );
  port (
    i_clk         : in  std_logic;
    i_first       : in  signed(g_width-1 downto 0);
    i_second      : in  signed(g_width-1 downto 0);
    i_sum         : in  signed(47 downto 0);  -- from the DSP before this one
    o_sum         : out signed(47 downto 0)
  );
end entity;

architecture rtl of resampler_tap_1_0 is

  signal first        : signed(g_multiplier_width-1 downto 0);
  signal second       : signed(g_multiplier_width-1 downto 0);
  signal pair         : signed(g_multiplier_width-1 downto 0);
  signal product      : signed(g_multiplier_width+17 downto 0);
  signal sum          : signed(47 downto 0) := (others => '0');
  -- Small coefficients would become adders of LUTs otherwise
  attribute use_dsp   : string;
  attribute use_dsp of product : signal is "yes";
  attribute use_dsp of sum     : signal is "yes";

begin

  assert g_width < g_multiplier_width report "the sum of two samples does not fit into the multiplier" severity failure;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      first   <= resize(i_first, g_multiplier_width);
      second  <= resize(i_second, g_multiplier_width);
      if g_subtract then
        pair  <= first - second;
      else
        pair  <= first + second;
      end if;
      product <= pair * to_signed(g_coefficient, 18);
      sum     <= i_sum + product;
    end if;
  end process;

  o_sum <= sum;

end architecture;
