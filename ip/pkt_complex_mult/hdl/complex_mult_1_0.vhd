--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   complex_mult_1_0
-- Description: Complex product of 27+27 and 18+18 bits, in four DSP48E2. All bits of the result are
--              kept. A new product in every clock, 4 clocks of latency.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity complex_mult_1_0 is
  generic (
    g_a_width : positive := 27;
    g_b_width : positive := 18
  );
  port (
    i_clk     : in  std_logic;
    i_a_i     : in  signed(g_a_width-1 downto 0);
    i_a_q     : in  signed(g_a_width-1 downto 0);
    i_b_i     : in  signed(g_b_width-1 downto 0);
    i_b_q     : in  signed(g_b_width-1 downto 0);
    o_p_i     : out signed(g_a_width+g_b_width downto 0);
    o_p_q     : out signed(g_a_width+g_b_width downto 0)
  );
end entity;

architecture rtl of complex_mult_1_0 is

  subtype t_a is signed(g_a_width-1 downto 0);
  subtype t_b is signed(g_b_width-1 downto 0);
  subtype t_product is signed(g_a_width+g_b_width-1 downto 0);

  -- The second product of each sum is one clock behind the first, so that the sum is made in the DSPs
  signal a_i, a_q, a_q_2        : t_a;
  signal b_i, b_q, b_i_2, b_q_2 : t_b;
  signal ii, qq, iq, qi         : t_product;
  signal ii_2, iq_2             : t_product;

begin

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      a_i   <= i_a_i;
      a_q   <= i_a_q;
      b_i   <= i_b_i;
      b_q   <= i_b_q;
      a_q_2 <= a_q;
      b_i_2 <= b_i;
      b_q_2 <= b_q;

      ii    <= a_i * b_i;
      iq    <= a_i * b_q;
      ii_2  <= ii;
      iq_2  <= iq;
      qq    <= a_q_2 * b_q_2;
      qi    <= a_q_2 * b_i_2;
      o_p_i <= resize(ii_2, o_p_i'length) - qq;
      o_p_q <= resize(iq_2, o_p_q'length) + qi;
    end if;
  end process;

end architecture;
