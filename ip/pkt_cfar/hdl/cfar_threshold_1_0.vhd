--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   cfar_threshold_1_0
-- Description: Compares the power of a cell with the average of the cells around it, in dB. A cell is a
--              crossing if its power is not 0, there are at least i_fewest cells around it, and
--                L(power) - (L(sum) - L(count)) > i_alpha  and  L(power) >= i_smallest
--              L is 10*log10, see power_db_1_0. All numbers have 12 bits behind the point inside, and
--              the outputs 8. Fully pipelined, c_threshold_latency clocks.
--              The average counts as 0 dB if it is lower, which is a power of 1. Else each single step of
--              rounding noise between zeros would be a crossing.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;

library dsp_coproc;
use dsp_coproc.pkg_cfar_1_0.all;

entity cfar_threshold_1_0 is
  port (
    i_clk       : in  std_logic;

    -- Do not change while cells of a packet are inside
    i_fewest    : in  unsigned(9 downto 0);   -- 1 to 512
    i_alpha     : in  unsigned(15 downto 0);
    i_smallest  : in  unsigned(15 downto 0);

    i_power     : in  unsigned(c_cfar_power_width-1 downto 0);
    i_sum       : in  unsigned(c_cfar_sum_width-1 downto 0);
    i_count     : in  unsigned(9 downto 0);   -- 0 to 512

    o_crossing  : out std_logic;
    o_magnitude : out unsigned(15 downto 0);
    o_noise     : out unsigned(15 downto 0)   -- the average
  );
end entity;

architecture rtl of cfar_threshold_1_0 is

  constant c_table_latency : positive := 3;

  -- Word k is L(k + 1)
  type t_table is array (0 to 511) of std_logic_vector(16 downto 0);

  function f_table return t_table is
    variable result : t_table;
    variable value  : real;
  begin
    for k in result'range loop
      value     := f_decibel(real(k + 1));
      result(k) := std_logic_vector(to_unsigned(integer(round(value * 2.0**c_db_fraction)), 17));
    end loop;
    return result;
  end function;

  constant c_table         : t_table := f_table;
  attribute rom_style      : string;

  signal count_late        : std_logic_vector(9 downto 0);
  signal table_address     : unsigned(8 downto 0);
  signal table_word        : std_logic_vector(16 downto 0);
  attribute rom_style of table_word : signal is "block";  -- on the constant Vivado ignores it
  signal count_level       : std_logic_vector(16 downto 0);

  signal power_level       : unsigned(19 downto 0);
  signal sum_level         : unsigned(19 downto 0);
  signal power_level_1     : unsigned(19 downto 0);
  signal power_level_2     : unsigned(19 downto 0);
  signal noise_level       : signed(20 downto 0);
  signal noise_rounded     : unsigned(15 downto 0);
  signal limit             : signed(21 downto 0);
  signal large             : std_logic;

  signal not_zero          : std_logic;
  signal enough            : std_logic;
  signal can_cross         : std_logic;
  signal can_cross_late    : std_logic_vector(0 downto 0);

  -- To 8 bits behind the point, and at least 0
  function f_round(level : signed(20 downto 0)) return unsigned is
    constant c_rounded : signed(20 downto 0) := shift_right(level + 8, 4);
  begin
    if c_rounded < 0 then
      return to_unsigned(0, 16);
    end if;
    return unsigned(c_rounded(15 downto 0));
  end function;

begin

  assert c_power_db_latency >= c_table_latency report "power_db_1_0 is too fast" severity failure;

  levels : entity dsp_coproc.power_db_1_0
    generic map (g_width => c_cfar_sum_width)
    port map (i_clk => i_clk, i_a => resize(i_power, c_cfar_sum_width), i_b => i_sum,
              o_a => power_level, o_b => sum_level);

  -- With a count of 0 this is the wrong word, but such a cell is never a crossing
  wait_count : entity dsp_coproc.cfar_clocks_1_0
    generic map (g_width => 10, g_clocks => c_power_db_latency - c_table_latency)
    port map (i_clk => i_clk, i_data => std_logic_vector(i_count), o_data => count_late);
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      table_address <= resize(unsigned(count_late) - 1, 9);
      table_word    <= c_table(to_integer(table_address));
      count_level   <= table_word;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      not_zero  <= or i_power;
      enough    <= '1' when i_count >= i_fewest else '0';
      can_cross <= not_zero and enough;
    end if;
  end process;
  wait_can_cross : entity dsp_coproc.cfar_clocks_1_0
    generic map (g_width => 1, g_clocks => c_power_db_latency)
    port map (i_clk => i_clk, i_data(0) => can_cross, o_data => can_cross_late);

  process (i_clk)
    variable average : signed(20 downto 0);
  begin
    if rising_edge(i_clk) then
      noise_level   <= signed('0' & sum_level) - signed(resize(unsigned(count_level), 21));
      power_level_1 <= power_level;

      average       := (others => '0') when noise_level < 0 else noise_level;
      limit         <= resize(average, 22) + signed(resize(i_alpha & "0000", 22));
      noise_rounded <= f_round(noise_level);
      power_level_2 <= power_level_1;
      large         <= '1' when power_level_1 >= i_smallest & "0000" else '0';

      o_crossing    <= '1' when can_cross_late(0) = '1' and large = '1' and signed(resize(power_level_2, 22)) > limit else '0';
      o_noise       <= noise_rounded;
      o_magnitude   <= f_round(signed('0' & power_level_2));
    end if;
  end process;

end architecture;
