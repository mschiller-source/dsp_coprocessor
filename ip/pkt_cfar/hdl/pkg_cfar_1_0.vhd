--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_cfar_1_0
-- Description: What the parts of the CFAR detector have in common: sizes and latencies, the parts of a
--              shifter that moves the leading one of a number to the top, and functions for tables.
--              Those of ieee.math_real are not equally exact in all tools, and a table then has a few
--              values that differ in the last bit. These use nothing but + - * and /.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package pkg_cfar_1_0 is

  constant c_cfar_data_width      : positive := 27;  -- of I and of Q
  constant c_cfar_power_width     : positive := 54;  -- I*I + Q*Q is at most 2**53
  constant c_cfar_sum_width       : positive := 63;  -- 512 of them are at most 2**62

  -- Clocks from an input to its result
  constant c_power_latency        : positive := 6;   -- cfar_power_1_0
  constant c_cells_latency        : positive := 3;   -- cfar_cells_1_0
  constant c_window_latency       : positive := c_power_latency + 4*c_cells_latency + 3;
  constant c_power_db_latency     : positive := 6;
  constant c_threshold_latency    : positive := c_power_db_latency + 3;
  constant c_cordic_phase_latency : positive := 23;

  constant c_db_fraction          : positive := 12;  -- bits behind the point of all numbers in dB

  -- One step of the shifter moves a number up by 0 to 3 groups of bits, until there is a one in the
  -- highest group. f_groups looks at the three highest groups, f_empty counts those above the first one
  -- that is not empty, and f_move_up moves the number.
  function f_groups(bits : std_logic_vector; group_size : positive) return std_logic_vector;
  function f_empty(groups : std_logic_vector(1 to 3)) return unsigned;
  function f_move_up(bits : std_logic_vector; empty : unsigned(1 downto 0); group_size : positive)
    return std_logic_vector;

  function f_decibel(value : real) return real;  -- 10 * log10(value), for 1 and more
  function f_arctan(value : real) return real;   -- for 0 to 1/2, in radians

end package;

package body pkg_cfar_1_0 is

  function f_groups(bits : std_logic_vector; group_size : positive) return std_logic_vector is
    constant c_bits  : std_logic_vector(bits'length-1 downto 0) := bits;
    variable result  : std_logic_vector(1 to 3);
  begin
    for k in 1 to 3 loop
      result(k) := or c_bits(bits'length-1-(k-1)*group_size downto bits'length-k*group_size);
    end loop;
    return result;
  end function;

  function f_empty(groups : std_logic_vector(1 to 3)) return unsigned is
  begin
    if groups(1) = '1' then
      return "00";
    elsif groups(2) = '1' then
      return "01";
    elsif groups(3) = '1' then
      return "10";
    end if;
    return "11";
  end function;

  function f_move_up(bits : std_logic_vector; empty : unsigned(1 downto 0); group_size : positive)
    return std_logic_vector is
  begin
    case empty is
      when "00"   => return bits;
      when "01"   => return std_logic_vector(shift_left(unsigned(bits), group_size));
      when "10"   => return std_logic_vector(shift_left(unsigned(bits), 2*group_size));
      when others => return std_logic_vector(shift_left(unsigned(bits), 3*group_size));
    end case;
  end function;

  -- 10 / ln(10) * ln(value), with ln(value) = halvings * ln(2) + 2 * artanh((rest-1) / (rest+1))
  function f_decibel(value : real) return real is
    constant c_ln_2   : real := 0.693147180559945309;
    constant c_ln_10  : real := 2.302585092994045684;
    variable rest     : real := value;
    variable halvings : real := 0.0;
    variable z        : real;
    variable power    : real;
    variable sum      : real;
  begin
    for k in 1 to 64 loop
      if rest >= 2.0 then
        rest     := rest / 2.0;
        halvings := halvings + 1.0;
      end if;
    end loop;
    z     := (rest - 1.0) / (rest + 1.0);  -- at most 1/3
    power := z;
    sum   := z;
    for k in 1 to 20 loop
      power := power * z * z;
      sum   := sum + power / real(2*k + 1);
    end loop;
    return (halvings * c_ln_2 + 2.0 * sum) * 10.0 / c_ln_10;
  end function;

  function f_arctan(value : real) return real is
    variable power : real := value;
    variable sum   : real := value;
  begin
    for k in 1 to 30 loop
      power := -power * value * value;
      sum   := sum + power / real(2*k + 1);
    end loop;
    return sum;
  end function;

end package body;
