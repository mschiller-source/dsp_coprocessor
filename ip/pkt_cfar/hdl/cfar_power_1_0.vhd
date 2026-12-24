--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   cfar_power_1_0
-- Description: I*I + Q*Q, exact, c_power_latency clocks later. Four DSP48E2 in one cascade.
--
-- A multiplier has 27 x 18 bits, so one factor is split: I = high * 2**17 + low, where low has no sign.
--   first and second DSP   I * I_low + Q * Q_low. The lowest 17 bits of the result are ready with it.
--   third and fourth DSP   the rest of that, shifted by 17 bits, + I * I_high + Q * Q_high
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_cfar_1_0.all;

entity cfar_power_1_0 is
  port (
    i_clk   : in  std_logic;
    i_i     : in  signed(c_cfar_data_width-1 downto 0);
    i_q     : in  signed(c_cfar_data_width-1 downto 0);
    o_power : out unsigned(c_cfar_power_width-1 downto 0)
  );
end entity;

architecture rtl of cfar_power_1_0 is

  constant c_low         : positive := 17;

  subtype t_part is signed(c_cfar_data_width-1 downto 0);
  subtype t_factor is signed(17 downto 0);
  subtype t_product is signed(c_cfar_data_width+17 downto 0);
  subtype t_sum is signed(47 downto 0);

  function f_low(value : t_part) return t_factor is
  begin
    return signed('0' & value(c_low-1 downto 0));
  end function;

  function f_high(value : t_part) return t_factor is
  begin
    return resize(shift_right(value, c_low), 18);
  end function;

  -- The number at the end is the clock in which a register has the value of a sample
  signal i_1, i_2, i_3           : t_part;
  signal q_1, q_2, q_3, q_4      : t_part;
  signal i_low_1                 : t_factor;
  signal q_low_1, q_low_2        : t_factor;
  signal i_high_1, i_high_2, i_high_3           : t_factor;
  signal q_high_1, q_high_2, q_high_3, q_high_4 : t_factor;
  signal i_low_product_2         : t_product;
  signal q_low_product_3         : t_product;
  signal i_high_product_4        : t_product;
  signal q_high_product_5        : t_product;
  signal sum_3, sum_4            : t_sum;
  signal sum_5, sum_6            : t_sum;
  signal low_5, low_6            : unsigned(c_low-1 downto 0);

begin

  assert c_power_latency = 6 report "c_power_latency is wrong" severity failure;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      i_1      <= i_i;
      i_2      <= i_1;
      i_3      <= i_2;
      i_low_1  <= f_low(i_i);
      i_high_1 <= f_high(i_i);
      i_high_2 <= i_high_1;
      i_high_3 <= i_high_2;
      q_1      <= i_q;
      q_2      <= q_1;
      q_3      <= q_2;
      q_4      <= q_3;
      q_low_1  <= f_low(i_q);
      q_low_2  <= q_low_1;
      q_high_1 <= f_high(i_q);
      q_high_2 <= q_high_1;
      q_high_3 <= q_high_2;
      q_high_4 <= q_high_3;

      i_low_product_2  <= i_1 * i_low_1;
      sum_3            <= resize(i_low_product_2, 48);

      q_low_product_3  <= q_2 * q_low_2;
      sum_4            <= sum_3 + q_low_product_3;

      i_high_product_4 <= i_3 * i_high_3;
      sum_5            <= shift_right(sum_4, c_low) + i_high_product_4;
      low_5            <= unsigned(sum_4(c_low-1 downto 0));

      q_high_product_5 <= q_4 * q_high_4;
      sum_6            <= sum_5 + q_high_product_5;
      low_6            <= low_5;
    end if;
  end process;

  o_power <= unsigned(sum_6(c_cfar_power_width-c_low-1 downto 0)) & low_6;

end architecture;
