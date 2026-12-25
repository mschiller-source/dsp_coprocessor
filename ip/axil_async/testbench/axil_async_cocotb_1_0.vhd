--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axil_async_cocotb_1_0
-- Description: Simulation only. Ports without records for dsp_coproc_python/cocotb_axil_async_1_0.py
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;
use dsp_coproc.pkg_axil_1_0.all;

entity axil_async_cocotb_1_0 is
  port (
    i_clk_master   : in  std_logic;
    i_reset_master : in  std_logic;
    s_axil_awaddr  : in  std_logic_vector(15 downto 0);
    s_axil_awvalid : in  std_logic;
    s_axil_awready : out std_logic;
    s_axil_wdata   : in  std_logic_vector(31 downto 0);
    s_axil_wstrb   : in  std_logic_vector(3 downto 0);
    s_axil_wvalid  : in  std_logic;
    s_axil_wready  : out std_logic;
    s_axil_bresp   : out std_logic_vector(1 downto 0);
    s_axil_bvalid  : out std_logic;
    s_axil_bready  : in  std_logic;
    s_axil_araddr  : in  std_logic_vector(15 downto 0);
    s_axil_arvalid : in  std_logic;
    s_axil_arready : out std_logic;
    s_axil_rdata   : out std_logic_vector(31 downto 0);
    s_axil_rresp   : out std_logic_vector(1 downto 0);
    s_axil_rvalid  : out std_logic;
    s_axil_rready  : in  std_logic;

    i_clk_slave    : in  std_logic;
    i_reset_slave  : in  std_logic;
    m_axil_awaddr  : out std_logic_vector(15 downto 0);
    m_axil_awvalid : out std_logic;
    m_axil_awready : in  std_logic;
    m_axil_wdata   : out std_logic_vector(31 downto 0);
    m_axil_wstrb   : out std_logic_vector(3 downto 0);
    m_axil_wvalid  : out std_logic;
    m_axil_wready  : in  std_logic;
    m_axil_bresp   : in  std_logic_vector(1 downto 0);
    m_axil_bvalid  : in  std_logic;
    m_axil_bready  : out std_logic;
    m_axil_araddr  : out std_logic_vector(15 downto 0);
    m_axil_arvalid : out std_logic;
    m_axil_arready : in  std_logic;
    m_axil_rdata   : in  std_logic_vector(31 downto 0);
    m_axil_rresp   : in  std_logic_vector(1 downto 0);
    m_axil_rvalid  : in  std_logic;
    m_axil_rready  : out std_logic
  );
end entity;

architecture rtl of axil_async_cocotb_1_0 is

  signal from_master : t_axil_to_slave;
  signal to_master   : t_axil_from_slave;
  signal to_slave    : t_axil_to_slave;
  signal from_slave  : t_axil_from_slave;

begin

  from_master.awaddr  <= s_axil_awaddr;
  from_master.awvalid <= s_axil_awvalid;
  from_master.wdata   <= s_axil_wdata;
  from_master.wstrb   <= s_axil_wstrb;
  from_master.wvalid  <= s_axil_wvalid;
  from_master.bready  <= s_axil_bready;
  from_master.araddr  <= s_axil_araddr;
  from_master.arvalid <= s_axil_arvalid;
  from_master.rready  <= s_axil_rready;
  s_axil_awready <= to_master.awready;
  s_axil_wready  <= to_master.wready;
  s_axil_bresp   <= to_master.bresp;
  s_axil_bvalid  <= to_master.bvalid;
  s_axil_arready <= to_master.arready;
  s_axil_rdata   <= to_master.rdata;
  s_axil_rresp   <= to_master.rresp;
  s_axil_rvalid  <= to_master.rvalid;

  m_axil_awaddr  <= to_slave.awaddr;
  m_axil_awvalid <= to_slave.awvalid;
  m_axil_wdata   <= to_slave.wdata;
  m_axil_wstrb   <= to_slave.wstrb;
  m_axil_wvalid  <= to_slave.wvalid;
  m_axil_bready  <= to_slave.bready;
  m_axil_araddr  <= to_slave.araddr;
  m_axil_arvalid <= to_slave.arvalid;
  m_axil_rready  <= to_slave.rready;
  from_slave.awready <= m_axil_awready;
  from_slave.wready  <= m_axil_wready;
  from_slave.bresp   <= m_axil_bresp;
  from_slave.bvalid  <= m_axil_bvalid;
  from_slave.arready <= m_axil_arready;
  from_slave.rdata   <= m_axil_rdata;
  from_slave.rresp   <= m_axil_rresp;
  from_slave.rvalid  <= m_axil_rvalid;

  dut : entity dsp_coproc.axil_async_1_0
    port map (
      i_clk_master   => i_clk_master,
      i_reset_master => i_reset_master,
      i_master       => from_master,
      o_master       => to_master,
      i_clk_slave    => i_clk_slave,
      i_reset_slave  => i_reset_slave,
      o_slave        => to_slave,
      i_slave        => from_slave
    );

end architecture;
