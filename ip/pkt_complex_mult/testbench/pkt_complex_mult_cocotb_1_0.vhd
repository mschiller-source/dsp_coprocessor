--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_complex_mult_cocotb_1_0
-- Description: Simulation only. Ports without records for dsp_coproc_python/cocotb_pkt_complex_mult_1_0.py
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;

entity pkt_complex_mult_cocotb_1_0 is
  generic (
    g_block_id       : natural
  );
  port (
    i_clk            : in  std_logic;
    i_reset          : in  std_logic;
    s1_axis_tdata    : in  std_logic_vector(63 downto 0);
    s1_axis_tuser    : in  std_logic_vector(2 downto 0);
    s1_axis_tlast    : in  std_logic;
    s1_axis_tvalid   : in  std_logic;
    s1_axis_tready   : out std_logic;
    s2_axis_tdata    : in  std_logic_vector(63 downto 0);
    s2_axis_tuser    : in  std_logic_vector(2 downto 0);
    s2_axis_tlast    : in  std_logic;
    s2_axis_tvalid   : in  std_logic;
    s2_axis_tready   : out std_logic;
    m1_axis_tdata    : out std_logic_vector(63 downto 0);
    m1_axis_tuser    : out std_logic_vector(2 downto 0);
    m1_axis_tlast    : out std_logic;
    m1_axis_tvalid   : out std_logic;
    m1_axis_tready   : in  std_logic
  );
end entity;

architecture sim of pkt_complex_mult_cocotb_1_0 is

  signal in_1  : t_stream;
  signal in_2  : t_stream;
  signal out_1 : t_stream;

begin

  in_1 <= (s1_axis_tdata, s1_axis_tuser, s1_axis_tlast, s1_axis_tvalid);
  in_2 <= (s2_axis_tdata, s2_axis_tuser, s2_axis_tlast, s2_axis_tvalid);
  (m1_axis_tdata, m1_axis_tuser, m1_axis_tlast, m1_axis_tvalid) <= out_1;

  dut : entity dsp_coproc.pkt_complex_mult_1_0
    generic map (g_block_id => g_block_id)
    port map (
      i_clk        => i_clk,
      i_reset      => i_reset,
      i_in_1       => in_1,
      o_in_1_ready => s1_axis_tready,
      i_in_2       => in_2,
      o_in_2_ready => s2_axis_tready,
      o_out        => out_1,
      i_out_ready  => m1_axis_tready
    );

end architecture;
