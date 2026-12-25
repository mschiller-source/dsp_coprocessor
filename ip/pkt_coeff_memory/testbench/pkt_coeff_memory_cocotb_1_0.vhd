--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_coeff_memory_cocotb_1_0
-- Description: Simulation only. Ports without records for dsp_coproc_python/cocotb_pkt_coeff_memory_1_0.py
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;
use dsp_coproc.pkg_axil_1_0.all;

entity pkt_coeff_memory_cocotb_1_0 is
  generic (
    g_block_id       : natural;
    g_num_sets       : positive;
    g_set_size_log2  : positive
  );
  port (
    i_clk            : in  std_logic;
    i_reset          : in  std_logic;
    s_axil_awaddr    : in  std_logic_vector(15 downto 0);
    s_axil_awvalid   : in  std_logic;
    s_axil_awready   : out std_logic;
    s_axil_wdata     : in  std_logic_vector(31 downto 0);
    s_axil_wstrb     : in  std_logic_vector(3 downto 0);
    s_axil_wvalid    : in  std_logic;
    s_axil_wready    : out std_logic;
    s_axil_bresp     : out std_logic_vector(1 downto 0);
    s_axil_bvalid    : out std_logic;
    s_axil_bready    : in  std_logic;
    s_axil_araddr    : in  std_logic_vector(15 downto 0);
    s_axil_arvalid   : in  std_logic;
    s_axil_arready   : out std_logic;
    s_axil_rdata     : out std_logic_vector(31 downto 0);
    s_axil_rresp     : out std_logic_vector(1 downto 0);
    s_axil_rvalid    : out std_logic;
    s_axil_rready    : in  std_logic;
    s1_axis_tdata    : in  std_logic_vector(63 downto 0);
    s1_axis_tuser    : in  std_logic_vector(2 downto 0);
    s1_axis_tlast    : in  std_logic;
    s1_axis_tvalid   : in  std_logic;
    s1_axis_tready   : out std_logic;
    m1_axis_tdata    : out std_logic_vector(63 downto 0);
    m1_axis_tuser    : out std_logic_vector(2 downto 0);
    m1_axis_tlast    : out std_logic;
    m1_axis_tvalid   : out std_logic;
    m1_axis_tready   : in  std_logic;
    m2_axis_tdata    : out std_logic_vector(63 downto 0);
    m2_axis_tuser    : out std_logic_vector(2 downto 0);
    m2_axis_tlast    : out std_logic;
    m2_axis_tvalid   : out std_logic;
    m2_axis_tready   : in  std_logic
  );
end entity;

architecture sim of pkt_coeff_memory_cocotb_1_0 is

  signal axil_in  : t_axil_to_slave;
  signal axil_out : t_axil_from_slave;
  signal in_1     : t_stream;
  signal out_1    : t_stream;
  signal out_2    : t_stream;

begin

  axil_in <= (awaddr  => s_axil_awaddr,
              awvalid => s_axil_awvalid,
              wdata   => s_axil_wdata,
              wstrb   => s_axil_wstrb,
              wvalid  => s_axil_wvalid,
              bready  => s_axil_bready,
              araddr  => s_axil_araddr,
              arvalid => s_axil_arvalid,
              rready  => s_axil_rready);
  s_axil_awready <= axil_out.awready;
  s_axil_wready  <= axil_out.wready;
  s_axil_bresp   <= axil_out.bresp;
  s_axil_bvalid  <= axil_out.bvalid;
  s_axil_arready <= axil_out.arready;
  s_axil_rdata   <= axil_out.rdata;
  s_axil_rresp   <= axil_out.rresp;
  s_axil_rvalid  <= axil_out.rvalid;

  in_1 <= (s1_axis_tdata, s1_axis_tuser, s1_axis_tlast, s1_axis_tvalid);
  (m1_axis_tdata, m1_axis_tuser, m1_axis_tlast, m1_axis_tvalid) <= out_1;
  (m2_axis_tdata, m2_axis_tuser, m2_axis_tlast, m2_axis_tvalid) <= out_2;

  dut : entity dsp_coproc.pkt_coeff_memory_1_0
    generic map (g_block_id => g_block_id, g_num_sets => g_num_sets, g_set_size_log2 => g_set_size_log2)
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      i_reset_axil  => i_reset,
      i_axil        => axil_in,
      o_axil        => axil_out,
      i_in          => in_1,
      o_in_ready    => s1_axis_tready,
      o_out_1       => out_1,
      i_out_1_ready => m1_axis_tready,
      o_out_2       => out_2,
      i_out_2_ready => m2_axis_tready
    );

end architecture;
