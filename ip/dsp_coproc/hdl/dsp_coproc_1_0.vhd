--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   dsp_coproc_1_0
-- Description: The DSP coprocessor: scatter gather DMA, router, and the processing blocks.
--
-- There are two clocks, and they can have any ratio and phase. i_clk is that of all ports, of the DMA and
-- its registers. i_clk_flow is that of the router and the blocks, so it sets how many samples per second
-- they can process. The DMA takes the packets from one to the other, and axil_async the registers of the blocks.
--
-- Block numbers in the packet header. They stay the same when a DMA channel is added.
--   0 to 7  DMA channels to software, as many as there are
--   8       coefficient memory
--   9, 16   complex multiplier
--   10, 11  FFT, each of them forward or inverse
--   12      NCO
--   13      decimating FIR filter
--   14      CFAR detector
--   15      resampler
--   17      correlators for navigation satellites
--
-- Registers, in windows of 4 KB:
--   0x0000  DMA, see axi_sgdma
--   0x1000  coefficient memory, see pkt_coeff_memory_regs
--   0x2000  FIR filter, see pkt_fir_regs
--   0x3000  codes of the navigation satellites, see pkt_tracker_regs
--   0xF000  which bitstream this is, see axil_fpga_version_regs. It is the last window, and stays there for good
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

entity dsp_coproc_1_0 is
  generic (
    g_num_from_software : positive range 1 to 8 := 2;
    g_num_to_software   : positive range 1 to 8 := 1;
    g_coeff_sets        : positive := 4;
    g_coeff_set_log2    : positive := 13;
    g_fft_max_log2      : positive := 13;
    g_fir_num_dsps      : positive := 32;  -- for I, and as many for Q
    g_tracker_channels  : positive range 1 to 4 := 4;    -- satellites in a packet
    g_tracker_code_log2 : positive range 9 to 16 := 14;  -- words of 64 chips for their codes
    g_version_file      : string := ""     -- which vivado/fpga_version.tcl has written, or "" if nobody has to know
  );
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;  -- synchronous, active high. A reset of one clock resets both.
    i_clk_flow     : in  std_logic;
    i_reset_flow   : in  std_logic;  -- synchronous to i_clk_flow, active high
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

architecture rtl of dsp_coproc_1_0 is

  constant c_block_coeff_memory : natural := 8;
  constant c_num_complex_mults  : natural := 2;
  constant c_block_fft          : natural := 10;  -- the first one
  constant c_num_ffts           : natural := 2;
  constant c_block_nco          : natural := 12;
  constant c_block_fir          : natural := 13;
  constant c_block_cfar         : natural := 14;
  constant c_block_resampler    : natural := 15;
  constant c_block_tracker      : natural := 17;  -- 16 is the second multiplier
  constant c_num_blocks         : natural := 18;
  type t_blocks is array (natural range <>) of natural;
  constant c_block_complex_mult : t_blocks(0 to c_num_complex_mults-1) := (9, 16);

  -- Router ports. DMA channels come first in the ones to the blocks.
  constant c_to_coeff_memory    : natural := g_num_to_software;
  constant c_to_complex_mult    : natural := g_num_to_software + 1;  -- two ports each
  constant c_to_fft             : natural := c_to_complex_mult + 2*c_num_complex_mults;
  constant c_to_nco             : natural := c_to_fft + c_num_ffts;
  constant c_to_fir             : natural := c_to_nco + 1;
  constant c_to_cfar            : natural := c_to_fir + 1;
  constant c_to_resampler       : natural := c_to_cfar + 1;
  constant c_to_tracker         : natural := c_to_resampler + 1;
  constant c_num_to_blocks      : natural := c_to_tracker + 1;
  constant c_from_coeff_1       : natural := 0;
  constant c_from_coeff_2       : natural := 1;
  constant c_from_complex_mult  : natural := 2;
  constant c_from_fft           : natural := c_from_complex_mult + c_num_complex_mults;
  constant c_from_nco_1         : natural := c_from_fft + c_num_ffts;
  constant c_from_nco_2         : natural := c_from_nco_1 + 1;
  constant c_from_fir           : natural := c_from_nco_2 + 1;
  constant c_from_cfar          : natural := c_from_fir + 1;
  constant c_from_resampler     : natural := c_from_cfar + 1;
  constant c_from_tracker       : natural := c_from_resampler + 1;
  constant c_num_from_blocks    : natural := c_from_tracker + 1;

  function f_blocks return t_block_ports_array is
    variable blocks : t_block_ports_array(0 to c_num_blocks-1) := (others => c_no_block);
  begin
    for k in 0 to g_num_to_software-1 loop
      blocks(k).in_1 := k;
    end loop;
    blocks(c_block_coeff_memory) := (in_1  => c_to_coeff_memory, in_2 => c_no_port,
                                     out_1 => c_from_coeff_1, out_2 => c_from_coeff_2);
    for k in 0 to c_num_complex_mults-1 loop
      blocks(c_block_complex_mult(k)) := (in_1  => c_to_complex_mult + 2*k, in_2 => c_to_complex_mult + 2*k + 1,
                                          out_1 => c_from_complex_mult + k, out_2 => c_no_port);
    end loop;
    for k in 0 to c_num_ffts-1 loop
      blocks(c_block_fft + k) := (in_1  => c_to_fft + k, in_2 => c_no_port,
                                  out_1 => c_from_fft + k, out_2 => c_no_port);
    end loop;
    blocks(c_block_nco) := (in_1 => c_to_nco, in_2 => c_no_port, out_1 => c_from_nco_1, out_2 => c_from_nco_2);
    blocks(c_block_fir) := (in_1 => c_to_fir, in_2 => c_no_port, out_1 => c_from_fir, out_2 => c_no_port);
    blocks(c_block_cfar) := (in_1 => c_to_cfar, in_2 => c_no_port, out_1 => c_from_cfar, out_2 => c_no_port);
    blocks(c_block_resampler) := (in_1  => c_to_resampler, in_2 => c_no_port,
                                  out_1 => c_from_resampler, out_2 => c_no_port);
    blocks(c_block_tracker) := (in_1 => c_to_tracker, in_2 => c_no_port, out_1 => c_from_tracker, out_2 => c_no_port);
    return blocks;
  end function;
  constant c_blocks : t_block_ports_array(0 to c_num_blocks-1) := f_blocks;

  -- The resets go to thousands of registers. They start at registers and not at the ports, so that a build of
  -- this block on its own routes them and checks their timing.
  signal reset               : std_logic;
  signal reset_flow          : std_logic;
  -- What can hang is in reset also when software resets the blocks: the packets in the router and in each block. All that
  -- has to do with registers and coefficients is not. Each block has registers of its own for both, a clock later. No
  -- packet and no register access can come so early.
  signal reset_blocks        : std_logic;  -- by software
  signal reset_router        : std_logic := '1';
  signal reset_block         : std_logic_vector(c_block_coeff_memory to c_num_blocks-1) := (others => '1');
  signal reset_axil          : std_logic_vector(0 to 2) := (others => '1');  -- as axil_to_blocks
  attribute keep             : string;
  attribute keep of reset_router : signal is "true";  -- or synthesis makes one register of them
  attribute keep of reset_block  : signal is "true";
  attribute keep of reset_axil   : signal is "true";

  signal axil_in             : t_axil_to_slave;
  signal axil_out            : t_axil_from_slave;
  signal axil_to_parts       : t_axil_to_slave_array(0 to 2);    -- the DMA, the version, and all blocks together
  signal axil_from_parts     : t_axil_from_slave_array(0 to 2);

  -- From here on all signals are with i_clk_flow
  signal axil_to_flow        : t_axil_to_slave;
  signal axil_from_flow      : t_axil_from_slave;
  signal axil_to_blocks      : t_axil_to_slave_array(0 to 2);
  signal axil_from_blocks    : t_axil_from_slave_array(0 to 2);

  signal packets             : t_stream_array(0 to g_num_from_software-1);
  signal packets_ready       : std_logic_vector(0 to g_num_from_software-1);
  signal cancel              : std_logic_vector(0 to g_num_from_software-1);
  signal waiting             : std_logic_vector(0 to g_num_from_software-1);
  signal drop                : std_logic_vector(0 to g_num_from_software-1);
  signal drop_reason         : t_drop_reason_array(0 to g_num_from_software-1);
  signal to_blocks           : t_stream_array(0 to c_num_to_blocks-1);
  signal to_blocks_ready     : std_logic_vector(0 to c_num_to_blocks-1);
  signal from_blocks         : t_stream_array(0 to c_num_from_blocks-1);
  signal from_blocks_ready   : std_logic_vector(0 to c_num_from_blocks-1);

begin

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
      reset_block  <= (others => reset_flow or reset_blocks);
      reset_axil   <= (others => reset_flow);
    end if;
  end process;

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

  m_axi_awsize   <= "100";  -- 16 bytes a beat
  m_axi_awburst  <= "01";   -- INCR
  m_axi_awcache  <= "0011"; -- normal memory, not cached
  m_axi_awprot   <= "000";
  m_axi_arsize   <= "100";
  m_axi_arburst  <= "01";
  m_axi_arcache  <= "0011";
  m_axi_arprot   <= "000";

  decoder : entity dsp_coproc.axil_decoder_1_0
    generic map (g_windows => (0, 15, c_axil_others), g_window_log2 => 12)
    port map (
      i_clk    => i_clk,
      i_reset  => reset,
      i_master => axil_in,
      o_master => axil_out,
      o_slaves => axil_to_parts,
      i_slaves => axil_from_parts
    );

  version : entity dsp_coproc.axil_fpga_version_1_0
    generic map (g_file => g_version_file)
    port map (
      i_clk   => i_clk,
      i_reset => reset,
      i_axil  => axil_to_parts(1),
      o_axil  => axil_from_parts(1)
    );

  axil_crossing : entity dsp_coproc.axil_async_1_0
    port map (
      i_clk_master   => i_clk,
      i_reset_master => reset,
      i_master       => axil_to_parts(2),
      o_master       => axil_from_parts(2),
      i_clk_slave    => i_clk_flow,
      i_reset_slave  => reset_flow,
      o_slave        => axil_to_flow,
      i_slave        => axil_from_flow
    );

  decoder_flow : entity dsp_coproc.axil_decoder_1_0
    generic map (g_windows => (1, 2, 3), g_window_log2 => 12)
    port map (
      i_clk    => i_clk_flow,
      i_reset  => reset_flow,
      i_master => axil_to_flow,
      o_master => axil_from_flow,
      o_slaves => axil_to_blocks,
      i_slaves => axil_from_blocks
    );

  dma : entity dsp_coproc.axi_sgdma_1_0
    generic map (g_num_from_software => g_num_from_software, g_num_to_software => g_num_to_software)
    port map (
      i_clk           => i_clk,
      i_reset         => reset,
      i_clk_flow      => i_clk_flow,
      i_reset_flow    => reset_flow,
      o_reset_blocks  => reset_blocks,
      i_axil          => axil_to_parts(0),
      o_axil          => axil_from_parts(0),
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
      i_streams       => to_blocks(0 to g_num_to_software-1),
      o_streams_ready => to_blocks_ready(0 to g_num_to_software-1)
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
      o_from_blocks_ready => from_blocks_ready,
      i_cancel            => cancel,
      o_waiting           => waiting,
      o_drop              => drop,
      o_drop_reason       => drop_reason
    );

  coeff_memory : entity dsp_coproc.pkt_coeff_memory_1_0
    generic map (g_block_id => c_block_coeff_memory, g_num_sets => g_coeff_sets, g_set_size_log2 => g_coeff_set_log2)
    port map (
      i_clk         => i_clk_flow,
      i_reset       => reset_block(c_block_coeff_memory),
      i_reset_axil  => reset_axil(0),
      i_axil        => axil_to_blocks(0),
      o_axil        => axil_from_blocks(0),
      i_in          => to_blocks(c_to_coeff_memory),
      o_in_ready    => to_blocks_ready(c_to_coeff_memory),
      o_out_1       => from_blocks(c_from_coeff_1),
      i_out_1_ready => from_blocks_ready(c_from_coeff_1),
      o_out_2       => from_blocks(c_from_coeff_2),
      i_out_2_ready => from_blocks_ready(c_from_coeff_2)
    );

  gen_complex_mults : for k in 0 to c_num_complex_mults-1 generate
    complex_mult : entity dsp_coproc.pkt_complex_mult_1_0
      generic map (g_block_id => c_block_complex_mult(k))
      port map (
        i_clk        => i_clk_flow,
        i_reset      => reset_block(c_block_complex_mult(k)),
        i_in_1       => to_blocks(c_to_complex_mult + 2*k),
        o_in_1_ready => to_blocks_ready(c_to_complex_mult + 2*k),
        i_in_2       => to_blocks(c_to_complex_mult + 2*k + 1),
        o_in_2_ready => to_blocks_ready(c_to_complex_mult + 2*k + 1),
        o_out        => from_blocks(c_from_complex_mult + k),
        i_out_ready  => from_blocks_ready(c_from_complex_mult + k)
      );
  end generate;

  gen_ffts : for k in 0 to c_num_ffts-1 generate
    fft : entity dsp_coproc.pkt_fft_1_0
      generic map (g_block_id => c_block_fft + k, g_max_log2 => g_fft_max_log2)
      port map (
        i_clk       => i_clk_flow,
        i_reset     => reset_block(c_block_fft + k),
        i_in        => to_blocks(c_to_fft + k),
        o_in_ready  => to_blocks_ready(c_to_fft + k),
        o_out       => from_blocks(c_from_fft + k),
        i_out_ready => from_blocks_ready(c_from_fft + k)
      );
  end generate;

  nco : entity dsp_coproc.pkt_nco_1_0
    generic map (g_block_id => c_block_nco)
    port map (
      i_clk         => i_clk_flow,
      i_reset       => reset_block(c_block_nco),
      i_in          => to_blocks(c_to_nco),
      o_in_ready    => to_blocks_ready(c_to_nco),
      o_out_1       => from_blocks(c_from_nco_1),
      i_out_1_ready => from_blocks_ready(c_from_nco_1),
      o_out_2       => from_blocks(c_from_nco_2),
      i_out_2_ready => from_blocks_ready(c_from_nco_2)
    );

  fir : entity dsp_coproc.pkt_fir_1_0
    generic map (g_block_id => c_block_fir, g_num_dsps => g_fir_num_dsps)
    port map (
      i_clk        => i_clk_flow,
      i_reset      => reset_block(c_block_fir),
      i_reset_axil => reset_axil(1),
      i_axil       => axil_to_blocks(1),
      o_axil       => axil_from_blocks(1),
      i_in         => to_blocks(c_to_fir),
      o_in_ready   => to_blocks_ready(c_to_fir),
      o_out        => from_blocks(c_from_fir),
      i_out_ready  => from_blocks_ready(c_from_fir)
    );

  cfar : entity dsp_coproc.pkt_cfar_1_0
    generic map (g_block_id => c_block_cfar)
    port map (
      i_clk       => i_clk_flow,
      i_reset     => reset_block(c_block_cfar),
      i_in        => to_blocks(c_to_cfar),
      o_in_ready  => to_blocks_ready(c_to_cfar),
      o_out       => from_blocks(c_from_cfar),
      i_out_ready => from_blocks_ready(c_from_cfar)
    );

  resampler : entity dsp_coproc.pkt_resampler_1_0
    generic map (g_block_id => c_block_resampler)
    port map (
      i_clk       => i_clk_flow,
      i_reset     => reset_block(c_block_resampler),
      i_in        => to_blocks(c_to_resampler),
      o_in_ready  => to_blocks_ready(c_to_resampler),
      o_out       => from_blocks(c_from_resampler),
      i_out_ready => from_blocks_ready(c_from_resampler)
    );

  tracker : entity dsp_coproc.pkt_tracker_1_0
    generic map (g_block_id => c_block_tracker, g_channels => g_tracker_channels, g_code_words_log2 => g_tracker_code_log2)
    port map (
      i_clk        => i_clk_flow,
      i_reset      => reset_block(c_block_tracker),
      i_reset_axil => reset_axil(2),
      i_axil       => axil_to_blocks(2),
      o_axil       => axil_from_blocks(2),
      i_in         => to_blocks(c_to_tracker),
      o_in_ready   => to_blocks_ready(c_to_tracker),
      o_out        => from_blocks(c_from_tracker),
      i_out_ready  => from_blocks_ready(c_from_tracker)
    );

end architecture;
