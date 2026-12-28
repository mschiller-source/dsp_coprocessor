--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   kr260_1_0
-- Description: The top level for the KRIA KR260: the coprocessor, connected to the processor system of the Zynq
--              UltraScale+, and its clocks. It has no Xilinx IP, only the primitives of pkg_kr260.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_axil_1_0.all;
use dsp_coproc.pkg_kr260_1_0.all;

entity kr260_1_0 is
  generic (
    g_num_from_software : positive range 1 to 8 := 2;
    g_num_to_software   : positive range 1 to 8 := 1;
    g_coeff_sets        : positive := 4;
    g_coeff_set_log2    : positive := 13;
    g_fft_max_log2      : positive := 13;
    g_fir_num_dsps      : positive := 32;
    g_tracker_channels  : positive range 1 to 4 := 4;
    g_tracker_code_log2 : positive range 9 to 16 := 14;
    g_version_file      : string := ""  -- as in dsp_coproc. vivado/build_board.tcl writes it, and sets this
  );
  port (
    o_fan_n : out std_logic;  -- fan of the board
    o_leds  : out std_logic_vector(1 downto 0)
  );
end entity;

architecture rtl of kr260_1_0 is

  signal pl_clk         : std_logic_vector(3 downto 0);
  signal ttc_wave       : std_logic_vector(2 downto 0);
  signal irq            : std_logic;

  signal clk            : std_logic;
  signal reset          : std_logic;
  signal clk_flow       : std_logic;
  signal reset_flow     : std_logic;

  -- From the processor to the registers: M_AXI_HPM0_FPD
  signal regs_awid      : std_logic_vector(15 downto 0);
  signal regs_awaddr    : std_logic_vector(39 downto 0);
  signal regs_awlen     : std_logic_vector(7 downto 0);
  signal regs_awsize    : std_logic_vector(2 downto 0);
  signal regs_awburst   : std_logic_vector(1 downto 0);
  signal regs_awvalid   : std_logic;
  signal regs_awready   : std_logic;
  signal regs_wdata     : std_logic_vector(127 downto 0);
  signal regs_wstrb     : std_logic_vector(15 downto 0);
  signal regs_wlast     : std_logic;
  signal regs_wvalid    : std_logic;
  signal regs_wready    : std_logic;
  signal regs_bid       : std_logic_vector(15 downto 0);
  signal regs_bresp     : std_logic_vector(1 downto 0);
  signal regs_bvalid    : std_logic;
  signal regs_bready    : std_logic;
  signal regs_arid      : std_logic_vector(15 downto 0);
  signal regs_araddr    : std_logic_vector(39 downto 0);
  signal regs_arlen     : std_logic_vector(7 downto 0);
  signal regs_arsize    : std_logic_vector(2 downto 0);
  signal regs_arburst   : std_logic_vector(1 downto 0);
  signal regs_arvalid   : std_logic;
  signal regs_arready   : std_logic;
  signal regs_rid       : std_logic_vector(15 downto 0);
  signal regs_rdata     : std_logic_vector(127 downto 0);
  signal regs_rresp     : std_logic_vector(1 downto 0);
  signal regs_rlast     : std_logic;
  signal regs_rvalid    : std_logic;
  signal regs_rready    : std_logic;
  signal axil_to_regs   : t_axil_to_slave;
  signal axil_from_regs : t_axil_from_slave;

  -- To memory: S_AXI_HP0_FPD
  signal mem_awaddr     : std_logic_vector(39 downto 0);
  signal mem_awlen      : std_logic_vector(7 downto 0);
  signal mem_awsize     : std_logic_vector(2 downto 0);
  signal mem_awburst    : std_logic_vector(1 downto 0);
  signal mem_awcache    : std_logic_vector(3 downto 0);
  signal mem_awprot     : std_logic_vector(2 downto 0);
  signal mem_awvalid    : std_logic;
  signal mem_awready    : std_logic;
  signal mem_wdata      : std_logic_vector(127 downto 0);
  signal mem_wstrb      : std_logic_vector(15 downto 0);
  signal mem_wlast      : std_logic;
  signal mem_wvalid     : std_logic;
  signal mem_wready     : std_logic;
  signal mem_bresp      : std_logic_vector(1 downto 0);
  signal mem_bvalid     : std_logic;
  signal mem_bready     : std_logic;
  signal mem_araddr     : std_logic_vector(39 downto 0);
  signal mem_arlen      : std_logic_vector(7 downto 0);
  signal mem_arsize     : std_logic_vector(2 downto 0);
  signal mem_arburst    : std_logic_vector(1 downto 0);
  signal mem_arcache    : std_logic_vector(3 downto 0);
  signal mem_arprot     : std_logic_vector(2 downto 0);
  signal mem_arvalid    : std_logic;
  signal mem_arready    : std_logic;
  signal mem_rdata      : std_logic_vector(127 downto 0);
  signal mem_rresp      : std_logic_vector(1 downto 0);
  signal mem_rlast      : std_logic;
  signal mem_rvalid     : std_logic;
  signal mem_rready     : std_logic;

  constant c_mem_address_width : natural := 49;  -- of the port

begin

  ps : component PS8
    port map (
      PLCLK          => pl_clk,
      EMIOTTC0WAVEO  => ttc_wave,
      PLPSIRQ0       => (0 => irq, others => '0'),
      -- Software looks here first: an access to registers without a clock would stop the processor for good
      EMIOGPIOI      => (0 => not reset, others => '0'),

      MAXIGP0ACLK    => clk,
      MAXIGP0AWID    => regs_awid,
      MAXIGP0AWADDR  => regs_awaddr,
      MAXIGP0AWLEN   => regs_awlen,
      MAXIGP0AWSIZE  => regs_awsize,
      MAXIGP0AWBURST => regs_awburst,
      MAXIGP0AWLOCK  => open,
      MAXIGP0AWCACHE => open,
      MAXIGP0AWPROT  => open,
      MAXIGP0AWQOS   => open,
      MAXIGP0AWUSER  => open,
      MAXIGP0AWVALID => regs_awvalid,
      MAXIGP0AWREADY => regs_awready,
      MAXIGP0WDATA   => regs_wdata,
      MAXIGP0WSTRB   => regs_wstrb,
      MAXIGP0WLAST   => regs_wlast,
      MAXIGP0WVALID  => regs_wvalid,
      MAXIGP0WREADY  => regs_wready,
      MAXIGP0BID     => regs_bid,
      MAXIGP0BRESP   => regs_bresp,
      MAXIGP0BVALID  => regs_bvalid,
      MAXIGP0BREADY  => regs_bready,
      MAXIGP0ARID    => regs_arid,
      MAXIGP0ARADDR  => regs_araddr,
      MAXIGP0ARLEN   => regs_arlen,
      MAXIGP0ARSIZE  => regs_arsize,
      MAXIGP0ARBURST => regs_arburst,
      MAXIGP0ARLOCK  => open,
      MAXIGP0ARCACHE => open,
      MAXIGP0ARPROT  => open,
      MAXIGP0ARQOS   => open,
      MAXIGP0ARUSER  => open,
      MAXIGP0ARVALID => regs_arvalid,
      MAXIGP0ARREADY => regs_arready,
      MAXIGP0RID     => regs_rid,
      MAXIGP0RDATA   => regs_rdata,
      MAXIGP0RRESP   => regs_rresp,
      MAXIGP0RLAST   => regs_rlast,
      MAXIGP0RVALID  => regs_rvalid,
      MAXIGP0RREADY  => regs_rready,

      SAXIGP2WCLK    => clk,
      SAXIGP2RCLK    => clk,
      SAXIGP2AWADDR  => std_logic_vector(resize(unsigned(mem_awaddr), c_mem_address_width)),
      SAXIGP2AWLEN   => mem_awlen,
      SAXIGP2AWSIZE  => mem_awsize,
      SAXIGP2AWBURST => mem_awburst,
      SAXIGP2AWCACHE => mem_awcache,
      SAXIGP2AWPROT  => mem_awprot,
      SAXIGP2AWVALID => mem_awvalid,
      SAXIGP2AWREADY => mem_awready,
      SAXIGP2WDATA   => mem_wdata,
      SAXIGP2WSTRB   => mem_wstrb,
      SAXIGP2WLAST   => mem_wlast,
      SAXIGP2WVALID  => mem_wvalid,
      SAXIGP2WREADY  => mem_wready,
      SAXIGP2BID     => open,  -- all bursts have ID 0
      SAXIGP2BRESP   => mem_bresp,
      SAXIGP2BVALID  => mem_bvalid,
      SAXIGP2BREADY  => mem_bready,
      SAXIGP2ARADDR  => std_logic_vector(resize(unsigned(mem_araddr), c_mem_address_width)),
      SAXIGP2ARLEN   => mem_arlen,
      SAXIGP2ARSIZE  => mem_arsize,
      SAXIGP2ARBURST => mem_arburst,
      SAXIGP2ARCACHE => mem_arcache,
      SAXIGP2ARPROT  => mem_arprot,
      SAXIGP2ARVALID => mem_arvalid,
      SAXIGP2ARREADY => mem_arready,
      SAXIGP2RID     => open,
      SAXIGP2RDATA   => mem_rdata,
      SAXIGP2RRESP   => mem_rresp,
      SAXIGP2RLAST   => mem_rlast,
      SAXIGP2RVALID  => mem_rvalid,
      SAXIGP2RREADY  => mem_rready
    );

  clocks : entity dsp_coproc.kr260_clocks_1_0
    port map (
      i_pl_clk     => pl_clk(0),
      o_clk        => clk,
      o_reset      => reset,
      o_clk_flow   => clk_flow,
      o_reset_flow => reset_flow
    );

  o_fan_n <= ttc_wave(2);
  o_leds  <= irq & not reset;

  registers : entity dsp_coproc.axi_to_axil_1_0
    generic map (g_data_width => 128, g_id_width => 16)
    port map (
      i_clk         => clk,
      i_reset       => reset,
      s_axi_awid    => regs_awid,
      s_axi_awaddr  => regs_awaddr(c_axil_address_width-1 downto 0),
      s_axi_awlen   => regs_awlen,
      s_axi_awsize  => regs_awsize,
      s_axi_awburst => regs_awburst,
      s_axi_awvalid => regs_awvalid,
      s_axi_awready => regs_awready,
      s_axi_wdata   => regs_wdata,
      s_axi_wstrb   => regs_wstrb,
      s_axi_wlast   => regs_wlast,
      s_axi_wvalid  => regs_wvalid,
      s_axi_wready  => regs_wready,
      s_axi_bid     => regs_bid,
      s_axi_bresp   => regs_bresp,
      s_axi_bvalid  => regs_bvalid,
      s_axi_bready  => regs_bready,
      s_axi_arid    => regs_arid,
      s_axi_araddr  => regs_araddr(c_axil_address_width-1 downto 0),
      s_axi_arlen   => regs_arlen,
      s_axi_arsize  => regs_arsize,
      s_axi_arburst => regs_arburst,
      s_axi_arvalid => regs_arvalid,
      s_axi_arready => regs_arready,
      s_axi_rid     => regs_rid,
      s_axi_rdata   => regs_rdata,
      s_axi_rresp   => regs_rresp,
      s_axi_rlast   => regs_rlast,
      s_axi_rvalid  => regs_rvalid,
      s_axi_rready  => regs_rready,
      o_axil        => axil_to_regs,
      i_axil        => axil_from_regs
    );

  coproc : entity dsp_coproc.dsp_coproc_1_0
    generic map (
      g_num_from_software => g_num_from_software,
      g_num_to_software   => g_num_to_software,
      g_coeff_sets        => g_coeff_sets,
      g_coeff_set_log2    => g_coeff_set_log2,
      g_fft_max_log2      => g_fft_max_log2,
      g_fir_num_dsps      => g_fir_num_dsps,
      g_tracker_channels  => g_tracker_channels,
      g_tracker_code_log2 => g_tracker_code_log2,
      g_version_file      => g_version_file
    )
    port map (
      i_clk          => clk,
      i_reset        => reset,
      i_clk_flow     => clk_flow,
      i_reset_flow   => reset_flow,
      o_irq          => irq,
      s_axil_awaddr  => axil_to_regs.awaddr,
      s_axil_awprot  => "000",
      s_axil_awvalid => axil_to_regs.awvalid,
      s_axil_awready => axil_from_regs.awready,
      s_axil_wdata   => axil_to_regs.wdata,
      s_axil_wstrb   => axil_to_regs.wstrb,
      s_axil_wvalid  => axil_to_regs.wvalid,
      s_axil_wready  => axil_from_regs.wready,
      s_axil_bresp   => axil_from_regs.bresp,
      s_axil_bvalid  => axil_from_regs.bvalid,
      s_axil_bready  => axil_to_regs.bready,
      s_axil_araddr  => axil_to_regs.araddr,
      s_axil_arprot  => "000",
      s_axil_arvalid => axil_to_regs.arvalid,
      s_axil_arready => axil_from_regs.arready,
      s_axil_rdata   => axil_from_regs.rdata,
      s_axil_rresp   => axil_from_regs.rresp,
      s_axil_rvalid  => axil_from_regs.rvalid,
      s_axil_rready  => axil_to_regs.rready,
      m_axi_awaddr   => mem_awaddr,
      m_axi_awlen    => mem_awlen,
      m_axi_awsize   => mem_awsize,
      m_axi_awburst  => mem_awburst,
      m_axi_awcache  => mem_awcache,
      m_axi_awprot   => mem_awprot,
      m_axi_awvalid  => mem_awvalid,
      m_axi_awready  => mem_awready,
      m_axi_wdata    => mem_wdata,
      m_axi_wstrb    => mem_wstrb,
      m_axi_wlast    => mem_wlast,
      m_axi_wvalid   => mem_wvalid,
      m_axi_wready   => mem_wready,
      m_axi_bresp    => mem_bresp,
      m_axi_bvalid   => mem_bvalid,
      m_axi_bready   => mem_bready,
      m_axi_araddr   => mem_araddr,
      m_axi_arlen    => mem_arlen,
      m_axi_arsize   => mem_arsize,
      m_axi_arburst  => mem_arburst,
      m_axi_arcache  => mem_arcache,
      m_axi_arprot   => mem_arprot,
      m_axi_arvalid  => mem_arvalid,
      m_axi_arready  => mem_arready,
      m_axi_rdata    => mem_rdata,
      m_axi_rresp    => mem_rresp,
      m_axi_rlast    => mem_rlast,
      m_axi_rvalid   => mem_rvalid,
      m_axi_rready   => mem_rready
    );

end architecture;
