--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_sine_1_0
-- Description: Sine and cosine of 0 to pi / 2, for the tables of the FFT and the NCO.
--              Those of ieee.math_real are not equally exact in all tools, and a table then has a few
--              values that differ in the last bit. These use nothing but + - * and /.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
package pkg_sine_1_0 is

  function f_sine(angle : real) return real;
  function f_cosine(angle : real) return real;

end package;

package body pkg_sine_1_0 is

  function f_series(first : real; angle : real; power : natural) return real is
    variable term : real := first;
    variable sum  : real := first;
  begin
    for k in 1 to 12 loop
      term := -term * angle * angle / real((power + 2*k - 1) * (power + 2*k));
      sum  := sum + term;
    end loop;
    return sum;
  end function;

  function f_sine(angle : real) return real is
  begin
    return f_series(angle, angle, 1);
  end function;

  function f_cosine(angle : real) return real is
  begin
    return f_series(1.0, angle, 0);
  end function;

end package body;
