--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axil_fpga_version_cocotb_1_0
-- Description: Simulation only. Ports without records for dsp_coproc_python/cocotb_axil_fpga_version_1_0.py
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;
use dsp_coproc.pkg_axil_1_0.all;

entity axil_fpga_version_cocotb_1_0 is
  generic (
    g_file         : string := ""
  );
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;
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
    s_axil_rready  : in  std_logic
  );
end entity;

architecture rtl of axil_fpga_version_cocotb_1_0 is

  signal from_master : t_axil_to_slave;
  signal to_master   : t_axil_from_slave;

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

  dut : entity dsp_coproc.axil_fpga_version_1_0
    generic map (g_file => g_file)
    port map (
      i_clk   => i_clk,
      i_reset => i_reset,
      i_axil  => from_master,
      o_axil  => to_master
    );

end architecture;
