--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_router_cocotb_1_0
-- Description: Simulation only. The router with small blocks around it, for the cocotb test
--              dsp_coproc_python/cocotb_pkt_router_1_0.py, which has the same list of blocks.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;
use dsp_coproc.pkg_pkt_router_1_0.all;

entity pkt_router_cocotb_1_0 is
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;

    s0_axis_tdata  : in  std_logic_vector(63 downto 0);
    s0_axis_tuser  : in  std_logic_vector(2 downto 0);
    s0_axis_tlast  : in  std_logic;
    s0_axis_tvalid : in  std_logic;
    s0_axis_tready : out std_logic;
    s1_axis_tdata  : in  std_logic_vector(63 downto 0);
    s1_axis_tuser  : in  std_logic_vector(2 downto 0);
    s1_axis_tlast  : in  std_logic;
    s1_axis_tvalid : in  std_logic;
    s1_axis_tready : out std_logic;
    s2_axis_tdata  : in  std_logic_vector(63 downto 0);
    s2_axis_tuser  : in  std_logic_vector(2 downto 0);
    s2_axis_tlast  : in  std_logic;
    s2_axis_tvalid : in  std_logic;
    s2_axis_tready : out std_logic;

    m0_axis_tdata  : out std_logic_vector(63 downto 0);
    m0_axis_tuser  : out std_logic_vector(2 downto 0);
    m0_axis_tlast  : out std_logic;
    m0_axis_tvalid : out std_logic;
    m0_axis_tready : in  std_logic;
    m1_axis_tdata  : out std_logic_vector(63 downto 0);
    m1_axis_tuser  : out std_logic_vector(2 downto 0);
    m1_axis_tlast  : out std_logic;
    m1_axis_tvalid : out std_logic;
    m1_axis_tready : in  std_logic;

    i_cancel       : in  std_logic_vector(2 downto 0);
    o_waiting      : out std_logic_vector(2 downto 0);
    o_drop         : out std_logic_vector(2 downto 0);
    o_drop_reason  : out std_logic_vector(8 downto 0)  -- 3 bits for each stream of packets
  );
end entity;

architecture sim of pkt_router_cocotb_1_0 is

  constant c_blocks : t_block_ports_array := (
    --      in_1  in_2  out_1 out_2
    0  => ( 0,    -1,   -1,   -1),  -- to the testbench
    1  => ( 1,    -1,   -1,   -1),
    2  => ( 2,    -1,    0,   -1),  -- 1 input, 1 output
    3  => ( 3,    -1,    1,   -1),
    4  => ( 4,    -1,    2,   -1),
    5  => ( 5,    -1,    3,    4),  -- 1 input, 2 outputs
    6  => ( 6,    -1,    5,    6),
    7  => ( 7,     8,    7,   -1),  -- 2 inputs, 1 output
    8  => ( 9,    10,    8,   -1));

  signal packets           : t_stream_array(0 to 2);
  signal packets_ready     : std_logic_vector(0 to 2);
  signal to_blocks         : t_stream_array(0 to 10);
  signal to_blocks_ready   : std_logic_vector(0 to 10);
  signal from_blocks       : t_stream_array(0 to 8);
  signal from_blocks_ready : std_logic_vector(0 to 8);
  signal cancel            : std_logic_vector(0 to 2);
  signal waiting           : std_logic_vector(0 to 2);
  signal drop              : std_logic_vector(0 to 2);
  signal drop_reason       : t_drop_reason_array(0 to 2);

begin

  packets(0) <= (s0_axis_tdata, s0_axis_tuser, s0_axis_tlast, s0_axis_tvalid);
  packets(1) <= (s1_axis_tdata, s1_axis_tuser, s1_axis_tlast, s1_axis_tvalid);
  packets(2) <= (s2_axis_tdata, s2_axis_tuser, s2_axis_tlast, s2_axis_tvalid);
  (s0_axis_tready, s1_axis_tready, s2_axis_tready) <= packets_ready;

  gen_control : for k in 0 to 2 generate
    cancel(k)                          <= i_cancel(k);
    o_waiting(k)                       <= waiting(k);
    o_drop(k)                          <= drop(k);
    o_drop_reason(3*k + 2 downto 3*k)  <= drop_reason(k);
  end generate;

  dut : entity dsp_coproc.pkt_router_1_0
    generic map (g_num_packets => 3, g_blocks => c_blocks)
    port map (
      i_clk               => i_clk,
      i_reset             => i_reset,
      i_packets           => packets,
      o_packets_ready     => packets_ready,
      o_to_blocks         => to_blocks,
      i_to_blocks_ready   => to_blocks_ready,
      i_from_blocks       => from_blocks,
      o_from_blocks_ready => from_blocks_ready,
      i_cancel            => cancel,
      o_waiting           => waiting,
      o_drop              => drop,
      o_drop_reason       => drop_reason
    );

  (m0_axis_tdata, m0_axis_tuser, m0_axis_tlast, m0_axis_tvalid) <= to_blocks(0);
  (m1_axis_tdata, m1_axis_tuser, m1_axis_tlast, m1_axis_tvalid) <= to_blocks(1);
  to_blocks_ready(0) <= m0_axis_tready;
  to_blocks_ready(1) <= m1_axis_tready;

  gen_blocks : for b in 2 to 8 generate
    constant c_two_inputs    : boolean  := c_blocks(b).in_2 >= 0;
    constant c_two_outputs   : boolean  := c_blocks(b).out_2 >= 0;
    signal   in_2            : t_stream := c_stream_idle;
    signal   in_2_ready      : std_logic;
    signal   out_2           : t_stream;
    signal   out_2_ready     : std_logic := '1';
  begin
    block_model : entity dsp_coproc.pkt_router_test_block_1_0
      generic map (
        g_two_inputs  => c_two_inputs,
        g_two_outputs => c_two_outputs,
        g_add         => b,
        g_depth_log2  => 1 + b mod 4
      )
      port map (
        i_clk         => i_clk,
        i_reset       => i_reset,
        i_in_1        => to_blocks(c_blocks(b).in_1),
        o_in_1_ready  => to_blocks_ready(c_blocks(b).in_1),
        i_in_2        => in_2,
        o_in_2_ready  => in_2_ready,
        o_out_1       => from_blocks(c_blocks(b).out_1),
        i_out_1_ready => from_blocks_ready(c_blocks(b).out_1),
        o_out_2       => out_2,
        i_out_2_ready => out_2_ready
      );
    gen_in_2 : if c_two_inputs generate
      in_2                            <= to_blocks(c_blocks(b).in_2);
      to_blocks_ready(c_blocks(b).in_2) <= in_2_ready;
    end generate;
    gen_out_2 : if c_two_outputs generate
      from_blocks(c_blocks(b).out_2)  <= out_2;
      out_2_ready                     <= from_blocks_ready(c_blocks(b).out_2);
    end generate;
  end generate;

end architecture;
