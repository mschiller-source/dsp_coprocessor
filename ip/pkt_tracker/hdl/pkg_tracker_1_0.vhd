--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_tracker_1_0
-- Description: Sizes and types of the tracking block. The format of the settings is in pkt_tracker_1_0.md
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package pkg_tracker_1_0 is

  constant c_tracker_correlators   : positive := 8;   -- of a satellite
  constant c_tracker_shapes        : positive := 8;
  constant c_tracker_common_words  : positive := 10;  -- settings of the packet, with the gain word
  constant c_tracker_channel_words : positive := 8;   -- settings of a satellite
  constant c_tracker_pattern       : positive := 33;  -- the longest one

  constant c_tracker_sample_width  : positive := 18;
  constant c_tracker_weight_width  : positive := 12;  -- a weight has 11 bits, and one more to change the sign of the lowest one
  constant c_tracker_sum_width     : positive := 48;

  subtype t_tracker_sample is signed(c_tracker_sample_width-1 downto 0);
  subtype t_tracker_weight is signed(c_tracker_weight_width-1 downto 0);
  subtype t_tracker_sum is signed(c_tracker_sum_width-1 downto 0);
  subtype t_tracker_code_address is unsigned(15 downto 0);
  type t_tracker_code_addresses is array (0 to 1) of t_tracker_code_address;  -- of codes A and B

  -- Clocks from a sample at tracker_code_1_0 to the time when it needs the same sample from the mixer
  constant c_tracker_mixer_stage   : positive := 7;
  -- And until the sums of the first correlator have it
  constant c_tracker_sum_stage     : positive := 10;

end package;
