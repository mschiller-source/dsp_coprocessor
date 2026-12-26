--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axis_crossbar_cocotb_1_0
-- Description: Simulation only. Ports without records for dsp_coproc_python/cocotb_axis_crossbar_1_0.py. The beats of
--              all ports are in one vector, those of port 0 in the lowest bits: of each last, user (3 bits) and data.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;

entity axis_crossbar_cocotb_1_0 is
  generic (
    g_num_inputs   : positive := 5;
    g_num_outputs  : positive := 4
  );
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;

    i_beats        : in  std_logic_vector(68*g_num_inputs-1 downto 0);
    i_valid        : in  std_logic_vector(g_num_inputs-1 downto 0);
    o_ready        : out std_logic_vector(g_num_inputs-1 downto 0);
    o_beats        : out std_logic_vector(68*g_num_outputs-1 downto 0);
    o_valid        : out std_logic_vector(g_num_outputs-1 downto 0);
    i_ready        : in  std_logic_vector(g_num_outputs-1 downto 0);

    i_connect      : in  std_logic;
    i_connect_drop : in  std_logic;
    i_input        : in  natural range 0 to g_num_inputs-1;
    i_output       : in  natural range 0 to g_num_outputs-1;
    o_input_busy   : out std_logic_vector(g_num_inputs-1 downto 0);
    o_output_busy  : out std_logic_vector(g_num_outputs-1 downto 0)
  );
end entity;

architecture sim of axis_crossbar_cocotb_1_0 is

  signal inputs        : t_stream_array(0 to g_num_inputs-1);
  signal inputs_ready  : std_logic_vector(0 to g_num_inputs-1);
  signal outputs       : t_stream_array(0 to g_num_outputs-1);
  signal outputs_ready : std_logic_vector(0 to g_num_outputs-1);
  signal input_busy    : std_logic_vector(0 to g_num_inputs-1);
  signal output_busy   : std_logic_vector(0 to g_num_outputs-1);

begin

  gen_inputs : for k in 0 to g_num_inputs-1 generate
    inputs(k).data  <= i_beats(68*k+63 downto 68*k);
    inputs(k).user  <= i_beats(68*k+66 downto 68*k+64);
    inputs(k).last  <= i_beats(68*k+67);
    inputs(k).valid <= i_valid(k);
    o_ready(k)      <= inputs_ready(k);
    o_input_busy(k) <= input_busy(k);
  end generate;

  gen_outputs : for k in 0 to g_num_outputs-1 generate
    o_beats(68*k+67 downto 68*k) <= outputs(k).last & outputs(k).user & outputs(k).data;
    o_valid(k)       <= outputs(k).valid;
    outputs_ready(k) <= i_ready(k);
    o_output_busy(k) <= output_busy(k);
  end generate;

  dut : entity dsp_coproc.axis_crossbar_1_0
    generic map (g_num_inputs => g_num_inputs, g_num_outputs => g_num_outputs)
    port map (
      i_clk          => i_clk,
      i_reset        => i_reset,
      i_streams      => inputs,
      o_ready        => inputs_ready,
      o_streams      => outputs,
      i_ready        => outputs_ready,
      i_connect      => i_connect,
      i_connect_drop => i_connect_drop,
      i_input        => i_input,
      i_output       => i_output,
      o_input_busy   => input_busy,
      o_output_busy  => output_busy
    );

end architecture;
