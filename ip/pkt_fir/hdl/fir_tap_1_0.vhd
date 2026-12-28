--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fir_tap_1_0
-- Description: One DSP48E2 with all of its registers:
--                o_sum = i_sum - (i_forward + i_backward) * i_coefficient
--              i_coefficient comes 1 clock after the samples, i_sum 3 clocks after them, and o_sum 4.
--
-- The product is subtracted, because the largest sum of 16 products is +2**47 and does not fit in the
-- 48 bits of the DSP. -2**47 does.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity fir_tap_1_0 is
  generic (
    g_data_width  : positive := 26  -- 24 fits into the DSP48E1 of the 7 series too
  );
  port (
    i_clk         : in  std_logic;
    i_forward     : in  signed(g_data_width-1 downto 0);
    i_backward    : in  signed(g_data_width-1 downto 0);
    i_coefficient : in  signed(17 downto 0);
    i_sum         : in  signed(47 downto 0);  -- from the DSP before this one
    o_sum         : out signed(47 downto 0)
  );
end entity;

architecture rtl of fir_tap_1_0 is

  signal forward     : signed(g_data_width downto 0);
  signal backward    : signed(g_data_width downto 0);
  signal pair        : signed(g_data_width downto 0);
  signal coefficient : signed(17 downto 0);
  signal product     : signed(g_data_width+18 downto 0);
  signal sum         : signed(47 downto 0) := (others => '0');

begin

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      forward     <= resize(i_forward, g_data_width + 1);
      backward    <= resize(i_backward, g_data_width + 1);
      pair        <= forward + backward;
      coefficient <= i_coefficient;
      product     <= pair * coefficient;
      sum         <= i_sum - product;
    end if;
  end process;

  o_sum <= sum;

end architecture;
