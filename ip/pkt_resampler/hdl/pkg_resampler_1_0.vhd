--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_resampler_1_0
-- Description: Coefficients and sizes of the resampler. dsp_coproc_python/resampler_coefficients_1_0.py has the
--              same coefficients, says how they were found, and works out how good they are.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package pkg_resampler_1_0 is

  type t_integers is array (natural range <>) of integer;
  type t_integers_2d is array (natural range <>, natural range <>) of integer;

  constant c_half_band_pairs   : positive := 16;
  constant c_farrow_pairs      : positive := 4;
  constant c_farrow_order      : positive := 4;

  -- All coefficients have 18 bits, and 2**17 is 1.
  -- Sample in the middle between two: sum of c_half_band(k) * (the k-th sample before it + the k-th one behind it)
  constant c_half_band         : t_integers(0 to c_half_band_pairs-1) :=
    (83114, -26840, 15109, -9798, 6688, -4633, 3195, -2166, 1429, -908, 550, -313, 164, -77, 30, -9);

  -- Result at nu = -1 to 1 between the 4th and the 5th of 8 samples w(0) to w(7):
  -- sum over p and k of nu**p * c_farrow(p, k) * (w(k) + (-1)**p * w(7-k))
  constant c_farrow            : t_integers_2d(0 to c_farrow_order, 0 to c_farrow_pairs-1) :=
    ((-622,  4363, -17626,  79418),
     ( 267, -1690,   7752, -82164),
     ( 710, -4962,  18881, -14626),
     (-211,  1453,  -7227,  15876),
     ( -97,   627,  -1293,    762));

  constant c_sample_width      : positive := 24;  -- of the input
  -- Between the stages, and of the result: 2 more bits. No signal can come out more than 2.4 times as large.
  constant c_inner_width       : positive := 26;
  constant c_nu_width          : positive := 18;

  -- Positions in the input: 8 bits for whole samples and 56 behind the point
  constant c_fraction_bits     : positive := 56;

  -- A result at t needs the samples from floor(t) - c_samples_before to floor(t) + c_samples_after
  constant c_samples_before    : positive := c_half_band_pairs + 1;
  constant c_samples_after     : positive := c_half_band_pairs + 2;

  -- Clocks from the input of an entity to its output
  constant c_tap_latency       : positive := 4;
  constant c_half_band_latency : positive := 2 + c_tap_latency + c_half_band_pairs/2 - 1 + 1;
  constant c_window_latency    : positive := 2;
  constant c_horner_latency    : positive := 3;
  constant c_farrow_latency    : positive := c_window_latency + c_tap_latency + c_farrow_pairs - 1
                                             + c_farrow_order*c_horner_latency;

end package;
