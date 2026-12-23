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

end package;
