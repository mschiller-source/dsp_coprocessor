--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   power_db_1_0
-- Description: Level in dB of two numbers at once, new ones in every clock, c_power_db_latency clocks of
--              latency. With e the position of the leading one of a number v, and m the 11 bits below it,
--                level = round(e * 10*log10(2) * 4096) + round(10*log10(1 + (m + 0.5)/2048) * 4096)
--              in 1/4096 dB. It is 0 for v = 0, and never further than 0.0014 dB from 10*log10(v) for others.
--
-- The leading one is moved to the top in three steps, by multiples of 16, of 4 and of 1. The table for m is
-- one block RAM, with a port for each of the two numbers.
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

entity power_db_1_0 is
  generic (
    g_width : positive range 16 to 64 := 63
  );
  port (
    i_clk   : in  std_logic;
    i_a     : in  unsigned(g_width-1 downto 0);
    i_b     : in  unsigned(g_width-1 downto 0);
    o_a     : out unsigned(19 downto 0);  -- 8 bits before the point, 12 behind it
    o_b     : out unsigned(19 downto 0)
  );
end entity;

architecture rtl of power_db_1_0 is

  constant c_scale         : real     := 2.0**c_db_fraction;
  constant c_m_width       : positive := 11;
  constant c_table_width   : positive := 14;  -- the largest value is 12328

  type t_table is array (0 to 2**c_m_width-1) of std_logic_vector(c_table_width-1 downto 0);
  type t_exponents is array (0 to 63) of unsigned(19 downto 0);

  function f_table return t_table is
    variable result : t_table;
    variable value  : real;
  begin
    for m in result'range loop
      value     := f_decibel(1.0 + (real(m) + 0.5) / 2.0**c_m_width);
      result(m) := std_logic_vector(to_unsigned(integer(round(value * c_scale)), c_table_width));
    end loop;
    return result;
  end function;

  function f_exponents return t_exponents is
    variable result : t_exponents;
  begin
    for e in result'range loop
      result(e) := to_unsigned(integer(round(real(e) * f_decibel(2.0) * c_scale)), 20);
    end loop;
    return result;
  end function;

  constant c_table         : t_table     := f_table;
  constant c_exponents     : t_exponents := f_exponents;

  type t_numbers is array (0 to 1) of unsigned(g_width-1 downto 0);
  type t_addresses is array (0 to 1) of unsigned(c_m_width-1 downto 0);
  type t_table_data is array (0 to 1) of std_logic_vector(c_table_width-1 downto 0);
  type t_levels is array (0 to 1) of unsigned(19 downto 0);
  signal number            : t_numbers;
  signal m                 : t_addresses;
  signal table_data        : t_table_data;
  signal table_data_2      : t_table_data;
  signal level             : t_levels;

  -- Vivado ignores it for the constants, but not for the registers of what is read from them
  attribute rom_style      : string;
  attribute rom_style of table_data : signal is "block";

begin

  number(0) <= i_a;
  number(1) <= i_b;
  o_a       <= level(0);
  o_b       <= level(1);

  gen_numbers : for n in 0 to 1 generate
    signal v        : std_logic_vector(63 downto 0);
    signal groups   : std_logic_vector(1 to 3);
    signal v_16     : std_logic_vector(63 downto 0);  -- moved by multiples of 16: 27 bits are used
    signal v_4      : std_logic_vector(63 downto 0);  -- and of 4: 15 bits are used
    signal v_1      : std_logic_vector(63 downto 0);
    signal empty_4  : unsigned(1 downto 0);
    signal empty_1  : unsigned(1 downto 0);
    signal e_16     : unsigned(1 downto 0);
    signal e_4      : unsigned(3 downto 0);
    signal e        : unsigned(5 downto 0);
    signal e_late   : unsigned(5 downto 0);
    signal zero     : std_logic;
    signal zero_1   : std_logic;
    signal zero_2   : std_logic;
    signal exponent : unsigned(19 downto 0);
    attribute rom_style of exponent : signal is "distributed";
  begin

    empty_4 <= f_empty(f_groups(v_16, 4));
    empty_1 <= f_empty(f_groups(v_4, 1));
    v_1     <= f_move_up(v_4, empty_1, 1);

    process (i_clk)
      variable empty_16 : unsigned(1 downto 0);
    begin
      if rising_edge(i_clk) then
        -- 1
        v        <= std_logic_vector(resize(number(n), 64));
        groups   <= f_groups(std_logic_vector(resize(number(n), 64)), 16);
        -- 2
        empty_16 := f_empty(groups);
        v_16     <= f_move_up(v, empty_16, 16);
        e_16     <= not empty_16;
        -- 3
        v_4      <= f_move_up(v_16, empty_4, 4);
        e_4      <= e_16 & not empty_4;
        -- 4
        m(n)     <= unsigned(v_1(62 downto 63-c_m_width));
        e        <= e_4 & not empty_1;
        zero     <= not v_1(63);
        -- 5, with the first clock of the block RAM
        e_late   <= e;
        zero_1   <= zero;
        -- 6
        exponent <= c_exponents(to_integer(e_late));
        zero_2   <= zero_1;
        -- 7
        level(n) <= exponent + unsigned(table_data_2(n));
        if zero_2 = '1' then
          level(n) <= (others => '0');
        end if;
      end if;
    end process;
  end generate;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      table_data(0) <= c_table(to_integer(m(0)));
      table_data(1) <= c_table(to_integer(m(1)));
      table_data_2  <= table_data;
    end if;
  end process;

end architecture;
