--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_fft_1_0
-- Description: Types of the FFT. The data has 27 bits and the twiddle factors 18, the size of one
--              DSP48E2 multiplier.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_pkt_shell_1_0.all;

package pkg_fft_1_0 is

  subtype t_fft_part is signed(c_data_width-1 downto 0);

  type t_fft_sample is record
    valid : std_logic;
    i     : t_fft_part;
    q     : t_fft_part;
  end record;
  type t_fft_sample_array is array (natural range <>) of t_fft_sample;

  constant c_fft_idle : t_fft_sample := ('0', (others => '0'), (others => '0'));

  type t_fft_settings is record
    size_log2       : unsigned(3 downto 0);
    inverse         : std_logic;
    output_centered : std_logic;              -- the first output is the most negative frequency
    input_centered  : std_logic;              -- the same for the input, for an inverse transform
    overlap         : unsigned(15 downto 0);  -- samples of the frame before that a frame starts with
    first           : unsigned(15 downto 0);  -- of the outputs of a frame that are sent
    count           : unsigned(15 downto 0);  -- how many of them
    shifts          : std_logic_vector(31 downto 0);
  end record;

  -- Sine and cosine of 0 to pi / 2. Those of ieee.math_real are not equally exact in all tools, and a
  -- table then has a few values that differ in the last bit. These use nothing but + - * and /.
  function f_sine(angle : real) return real;
  function f_cosine(angle : real) return real;

end package;

package body pkg_fft_1_0 is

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
