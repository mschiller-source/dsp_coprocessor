--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_pkt_shell_1_0
-- Description: What all blocks with a pkt_shell have in common
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;

package pkg_pkt_shell_1_0 is

  -- One DSP48E2 multiplies 27 by 18 bits
  constant c_data_width        : positive := 27;
  constant c_coefficient_width : positive := 18;

  constant c_shift_round_latency : positive := 4;
  constant c_gain_latency        : positive := 3;

  -- Shifts are -16 to 15. A packet with others is an error.
  function f_gain_ok(gain : t_gain) return boolean;

end package;

package body pkg_pkt_shell_1_0 is

  function f_gain_ok(gain : t_gain) return boolean is
    function f_shift_ok(shift : signed(7 downto 0)) return boolean is
    begin
      return shift >= -16 and shift <= 15;
    end function;
  begin
    return f_shift_ok(gain.in_shift) and f_shift_ok(gain.in_shift_2) and f_shift_ok(gain.out_shift);
  end function;

end package body;
