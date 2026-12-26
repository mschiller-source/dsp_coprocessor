--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_to_axil_cocotb_1_0
-- Description: Simulation only. Ports without records for dsp_coproc_python/cocotb_axi_to_axil_1_0.py
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;
use dsp_coproc.pkg_axil_1_0.all;

entity axi_to_axil_cocotb_1_0 is
  generic (
    g_data_width    : positive := 128;
    g_id_width      : positive := 16;
    g_report_errors : boolean := false
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;
    s_axi_awid    : in  std_logic_vector(g_id_width-1 downto 0);
    s_axi_awaddr  : in  std_logic_vector(15 downto 0);
    s_axi_awlen   : in  std_logic_vector(7 downto 0);
    s_axi_awsize  : in  std_logic_vector(2 downto 0);
    s_axi_awburst : in  std_logic_vector(1 downto 0);
    s_axi_awvalid : in  std_logic;
    s_axi_awready : out std_logic;
    s_axi_wdata   : in  std_logic_vector(g_data_width-1 downto 0);
    s_axi_wstrb   : in  std_logic_vector(g_data_width/8-1 downto 0);
    s_axi_wlast   : in  std_logic;
    s_axi_wvalid  : in  std_logic;
    s_axi_wready  : out std_logic;
    s_axi_bid     : out std_logic_vector(g_id_width-1 downto 0);
    s_axi_bresp   : out std_logic_vector(1 downto 0);
    s_axi_bvalid  : out std_logic;
    s_axi_bready  : in  std_logic;
    s_axi_arid    : in  std_logic_vector(g_id_width-1 downto 0);
    s_axi_araddr  : in  std_logic_vector(15 downto 0);
    s_axi_arlen   : in  std_logic_vector(7 downto 0);
    s_axi_arsize  : in  std_logic_vector(2 downto 0);
    s_axi_arburst : in  std_logic_vector(1 downto 0);
    s_axi_arvalid : in  std_logic;
    s_axi_arready : out std_logic;
    s_axi_rid     : out std_logic_vector(g_id_width-1 downto 0);
    s_axi_rdata   : out std_logic_vector(g_data_width-1 downto 0);
    s_axi_rresp   : out std_logic_vector(1 downto 0);
    s_axi_rlast   : out std_logic;
    s_axi_rvalid  : out std_logic;
    s_axi_rready  : in  std_logic;
    m_axil_awaddr : out std_logic_vector(15 downto 0);
    m_axil_awvalid: out std_logic;
    m_axil_wdata  : out std_logic_vector(31 downto 0);
    m_axil_wstrb  : out std_logic_vector(3 downto 0);
    m_axil_wvalid : out std_logic;
    m_axil_bready : out std_logic;
    m_axil_araddr : out std_logic_vector(15 downto 0);
    m_axil_arvalid: out std_logic;
    m_axil_rready : out std_logic;
    m_axil_awready: in  std_logic;
    m_axil_wready : in  std_logic;
    m_axil_bresp  : in  std_logic_vector(1 downto 0);
    m_axil_bvalid : in  std_logic;
    m_axil_arready: in  std_logic;
    m_axil_rdata  : in  std_logic_vector(31 downto 0);
    m_axil_rresp  : in  std_logic_vector(1 downto 0);
    m_axil_rvalid : in  std_logic
  );
end entity;

architecture rtl of axi_to_axil_cocotb_1_0 is

  signal to_slave   : t_axil_to_slave;
  signal from_slave : t_axil_from_slave;

begin

  m_axil_awaddr   <= to_slave.awaddr;
  m_axil_awvalid  <= to_slave.awvalid;
  m_axil_wdata    <= to_slave.wdata;
  m_axil_wstrb    <= to_slave.wstrb;
  m_axil_wvalid   <= to_slave.wvalid;
  m_axil_bready   <= to_slave.bready;
  m_axil_araddr   <= to_slave.araddr;
  m_axil_arvalid  <= to_slave.arvalid;
  m_axil_rready   <= to_slave.rready;
  from_slave.awready  <= m_axil_awready;
  from_slave.wready   <= m_axil_wready;
  from_slave.bresp    <= m_axil_bresp;
  from_slave.bvalid   <= m_axil_bvalid;
  from_slave.arready  <= m_axil_arready;
  from_slave.rdata    <= m_axil_rdata;
  from_slave.rresp    <= m_axil_rresp;
  from_slave.rvalid   <= m_axil_rvalid;

  dut : entity dsp_coproc.axi_to_axil_1_0
    generic map (g_data_width => g_data_width, g_id_width => g_id_width, g_report_errors => g_report_errors)
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      s_axi_awid    => s_axi_awid,
      s_axi_awaddr  => s_axi_awaddr,
      s_axi_awlen   => s_axi_awlen,
      s_axi_awsize  => s_axi_awsize,
      s_axi_awburst => s_axi_awburst,
      s_axi_awvalid => s_axi_awvalid,
      s_axi_awready => s_axi_awready,
      s_axi_wdata   => s_axi_wdata,
      s_axi_wstrb   => s_axi_wstrb,
      s_axi_wlast   => s_axi_wlast,
      s_axi_wvalid  => s_axi_wvalid,
      s_axi_wready  => s_axi_wready,
      s_axi_bid     => s_axi_bid,
      s_axi_bresp   => s_axi_bresp,
      s_axi_bvalid  => s_axi_bvalid,
      s_axi_bready  => s_axi_bready,
      s_axi_arid    => s_axi_arid,
      s_axi_araddr  => s_axi_araddr,
      s_axi_arlen   => s_axi_arlen,
      s_axi_arsize  => s_axi_arsize,
      s_axi_arburst => s_axi_arburst,
      s_axi_arvalid => s_axi_arvalid,
      s_axi_arready => s_axi_arready,
      s_axi_rid     => s_axi_rid,
      s_axi_rdata   => s_axi_rdata,
      s_axi_rresp   => s_axi_rresp,
      s_axi_rlast   => s_axi_rlast,
      s_axi_rvalid  => s_axi_rvalid,
      s_axi_rready  => s_axi_rready,
      o_axil        => to_slave,
      i_axil        => from_slave
    );

end architecture;
