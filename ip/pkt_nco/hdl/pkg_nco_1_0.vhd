--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_nco_1_0
-- Description: Sizes of the NCO, and the random numbers of its dither
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package pkg_nco_1_0 is

  constant c_phase_width        : positive := 48;  -- 2**48 is a full turn
  subtype t_phase is unsigned(c_phase_width-1 downto 0);

  constant c_sincos_phase_width : positive := 29;  -- the part of the phase that nco_sincos uses
  constant c_sincos_latency     : positive := 10;

  -- Random numbers: a xorshift generator (Marsaglia, 2003), which repeats after 2**64 - 1 numbers.
  -- Consecutive ones have nothing in common, unlike those of an LFSR that moves by one bit.
  subtype t_random is unsigned(63 downto 0);
  function f_random_first(seed : std_logic_vector(31 downto 0)) return t_random;
  function f_random_next(state : t_random) return t_random;

end package;

package body pkg_nco_1_0 is

  function f_random_first(seed : std_logic_vector(31 downto 0)) return t_random is
  begin
    -- Two different constants, so that it is never zero, from which the generator would not move
    return unsigned(seed xor x"9E3779B9") & unsigned(seed xor x"7F4A7C15");
  end function;

  function f_random_next(state : t_random) return t_random is
    variable x : t_random := state;
  begin
    x := x xor shift_left(x, 13);
    x := x xor shift_right(x, 7);
    x := x xor shift_left(x, 17);
    return x;
  end function;

end package body;
