--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_two_clocks_1_0
-- Description: Wrapper for cocotb: the DMA and the router as in dsp_coproc_loopback, but with a clock of
--              its own for the router. The tests are those of dsp_coproc_loopback, and some for the two clocks.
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
use dsp_coproc.pkg_axil_1_0.all;
use dsp_coproc.pkg_axi_sgdma_1_0.all;

entity axi_sgdma_two_clocks_1_0 is
  generic (
    g_num_from_software : positive range 1 to 8 := 2;
    g_num_to_software   : positive range 1 to 8 := 1
  );
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;  -- synchronous, active high
    i_clk_flow     : in  std_logic;
    i_reset_flow   : in  std_logic;

    -- With i_clk_flow: what happens between DMA and router, one bit for each channel
    o_word_sent    : out std_logic_vector(0 to g_num_from_software-1);  -- a word from software moves
    o_word_taken   : out std_logic_vector(0 to g_num_to_software-1);    -- a word to software moves
    o_dropped      : out std_logic_vector(0 to g_num_from_software-1);  -- the router drops a packet
    o_waits        : out std_logic_vector(0 to g_num_from_software-1);  -- a packet waits for its route
    o_irq          : out std_logic;  -- level, active high

    -- Registers
    s_axil_awaddr  : in  std_logic_vector(15 downto 0);
    s_axil_awprot  : in  std_logic_vector(2 downto 0);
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
    s_axil_arprot  : in  std_logic_vector(2 downto 0);
    s_axil_arvalid : in  std_logic;
    s_axil_arready : out std_logic;
    s_axil_rdata   : out std_logic_vector(31 downto 0);
    s_axil_rresp   : out std_logic_vector(1 downto 0);
    s_axil_rvalid  : out std_logic;
    s_axil_rready  : in  std_logic;

    -- Memory, for a high performance port of the processing system
    m_axi_awaddr   : out std_logic_vector(39 downto 0);
    m_axi_awlen    : out std_logic_vector(7 downto 0);
    m_axi_awsize   : out std_logic_vector(2 downto 0);
    m_axi_awburst  : out std_logic_vector(1 downto 0);
    m_axi_awcache  : out std_logic_vector(3 downto 0);
    m_axi_awprot   : out std_logic_vector(2 downto 0);
    m_axi_awvalid  : out std_logic;
    m_axi_awready  : in  std_logic;
    m_axi_wdata    : out std_logic_vector(127 downto 0);
    m_axi_wstrb    : out std_logic_vector(15 downto 0);
    m_axi_wlast    : out std_logic;
    m_axi_wvalid   : out std_logic;
    m_axi_wready   : in  std_logic;
    m_axi_bresp    : in  std_logic_vector(1 downto 0);
    m_axi_bvalid   : in  std_logic;
    m_axi_bready   : out std_logic;
    m_axi_araddr   : out std_logic_vector(39 downto 0);
    m_axi_arlen    : out std_logic_vector(7 downto 0);
    m_axi_arsize   : out std_logic_vector(2 downto 0);
    m_axi_arburst  : out std_logic_vector(1 downto 0);
    m_axi_arcache  : out std_logic_vector(3 downto 0);
    m_axi_arprot   : out std_logic_vector(2 downto 0);
    m_axi_arvalid  : out std_logic;
    m_axi_arready  : in  std_logic;
    m_axi_rdata    : in  std_logic_vector(127 downto 0);
    m_axi_rresp    : in  std_logic_vector(1 downto 0);
    m_axi_rlast    : in  std_logic;
    m_axi_rvalid   : in  std_logic;
    m_axi_rready   : out std_logic
  );
end entity;

architecture rtl of axi_sgdma_two_clocks_1_0 is

  function f_blocks return t_block_ports_array is
    -- Questa 2025.2 needs the initial value: without it the array has the size of the generic's default
    variable blocks : t_block_ports_array(0 to g_num_to_software-1) := (others => c_no_block);
  begin
    for k in blocks'range loop
      blocks(k).in_1 := k;
    end loop;
    return blocks;
  end function;
  constant c_blocks : t_block_ports_array(0 to g_num_to_software-1) := f_blocks;

  signal reset               : std_logic;
  signal reset_flow          : std_logic;
  signal reset_blocks        : std_logic;  -- by software
  signal reset_router        : std_logic := '1';

  signal axil_to_dma         : t_axil_to_slave;
  signal axil_from_dma       : t_axil_from_slave;

  signal packets             : t_stream_array(0 to g_num_from_software-1);
  signal packets_ready       : std_logic_vector(0 to g_num_from_software-1);
  signal cancel              : std_logic_vector(0 to g_num_from_software-1);
  signal waiting             : std_logic_vector(0 to g_num_from_software-1);
  signal drop                : std_logic_vector(0 to g_num_from_software-1);
  signal drop_reason         : t_drop_reason_array(0 to g_num_from_software-1);
  signal to_blocks           : t_stream_array(0 to g_num_to_software-1);
  signal to_blocks_ready     : std_logic_vector(0 to g_num_to_software-1);
  -- No block has an output yet, but the router always has at least one port for them
  signal from_blocks         : t_stream_array(0 to 0) := (others => c_stream_idle);

begin

  process (all)
  begin
    for k in packets'range loop
      o_word_sent(k) <= packets(k).valid and packets_ready(k);
    end loop;
    for k in to_blocks'range loop
      o_word_taken(k) <= to_blocks(k).valid and to_blocks_ready(k);
    end loop;
  end process;
  o_dropped <= drop;
  o_waits   <= waiting;

  resets : entity dsp_coproc.sync_reset_1_0
    port map (
      i_clk_a   => i_clk,
      i_reset_a => i_reset,
      o_reset_a => reset,
      i_clk_b   => i_clk_flow,
      i_reset_b => i_reset_flow,
      o_reset_b => reset_flow
    );

  process (i_clk_flow)
  begin
    if rising_edge(i_clk_flow) then
      reset_router <= reset_flow or reset_blocks;
    end if;
  end process;

  axil_to_dma <= (awaddr  => s_axil_awaddr,
                  awvalid => s_axil_awvalid,
                  wdata   => s_axil_wdata,
                  wstrb   => s_axil_wstrb,
                  wvalid  => s_axil_wvalid,
                  bready  => s_axil_bready,
                  araddr  => s_axil_araddr,
                  arvalid => s_axil_arvalid,
                  rready  => s_axil_rready);
  s_axil_awready <= axil_from_dma.awready;
  s_axil_wready  <= axil_from_dma.wready;
  s_axil_bresp   <= axil_from_dma.bresp;
  s_axil_bvalid  <= axil_from_dma.bvalid;
  s_axil_arready <= axil_from_dma.arready;
  s_axil_rdata   <= axil_from_dma.rdata;
  s_axil_rresp   <= axil_from_dma.rresp;
  s_axil_rvalid  <= axil_from_dma.rvalid;

  m_axi_awsize   <= "100";  -- 16 bytes a beat
  m_axi_awburst  <= "01";   -- INCR
  m_axi_awcache  <= "0011"; -- normal memory, not cached
  m_axi_awprot   <= "000";
  m_axi_arsize   <= "100";
  m_axi_arburst  <= "01";
  m_axi_arcache  <= "0011";
  m_axi_arprot   <= "000";

  dma : entity dsp_coproc.axi_sgdma_1_0
    generic map (g_num_from_software => g_num_from_software, g_num_to_software => g_num_to_software)
    port map (
      i_clk           => i_clk,
      i_reset         => reset,
      i_clk_flow      => i_clk_flow,
      i_reset_flow    => reset_flow,
      o_reset_blocks  => reset_blocks,
      i_axil          => axil_to_dma,
      o_axil          => axil_from_dma,
      o_irq           => o_irq,
      m_axi_awaddr    => m_axi_awaddr,
      m_axi_awlen     => m_axi_awlen,
      m_axi_awvalid   => m_axi_awvalid,
      m_axi_awready   => m_axi_awready,
      m_axi_wdata     => m_axi_wdata,
      m_axi_wstrb     => m_axi_wstrb,
      m_axi_wlast     => m_axi_wlast,
      m_axi_wvalid    => m_axi_wvalid,
      m_axi_wready    => m_axi_wready,
      m_axi_bresp     => m_axi_bresp,
      m_axi_bvalid    => m_axi_bvalid,
      m_axi_bready    => m_axi_bready,
      m_axi_araddr    => m_axi_araddr,
      m_axi_arlen     => m_axi_arlen,
      m_axi_arvalid   => m_axi_arvalid,
      m_axi_arready   => m_axi_arready,
      m_axi_rdata     => m_axi_rdata,
      m_axi_rresp     => m_axi_rresp,
      m_axi_rlast     => m_axi_rlast,
      m_axi_rvalid    => m_axi_rvalid,
      m_axi_rready    => m_axi_rready,
      o_streams       => packets,
      i_streams_ready => packets_ready,
      o_cancel        => cancel,
      i_waiting       => waiting,
      i_drop          => drop,
      i_drop_reason   => drop_reason,
      i_streams       => to_blocks,
      o_streams_ready => to_blocks_ready
    );

  router : entity dsp_coproc.pkt_router_1_0
    generic map (g_num_packets => g_num_from_software, g_blocks => c_blocks)
    port map (
      i_clk               => i_clk_flow,
      i_reset             => reset_router,
      i_packets           => packets,
      o_packets_ready     => packets_ready,
      o_to_blocks         => to_blocks,
      i_to_blocks_ready   => to_blocks_ready,
      i_from_blocks       => from_blocks,
      o_from_blocks_ready => open,
      i_cancel            => cancel,
      o_waiting           => waiting,
      o_drop              => drop,
      o_drop_reason       => drop_reason
    );

end architecture;
