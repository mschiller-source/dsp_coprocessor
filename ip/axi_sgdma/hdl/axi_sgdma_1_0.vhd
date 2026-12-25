--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_1_0
-- Description: Scatter gather DMA with any number of channels, 1 to 8 each way. Channels from
--              software read packets from memory and send them to the router; channels to software
--              write packets to memory. See pkg_axi_sgdma for the descriptors, and ../docs for the
--              registers.
--              The router has a clock of its own, i_clk_flow. It can be the same as i_clk.
--
-- Register windows of 64 bytes:
--   0x000             global, axi_sgdma_global_regs
--   0x400 + 0x40 * n  channel n from software, axi_sgdma_channel_regs
--   0x600 + 0x40 * n  channel n to software, axi_sgdma_channel_regs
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

entity axi_sgdma_1_0 is
  generic (
    g_num_from_software : positive range 1 to 8 := 2;
    g_num_to_software   : positive range 1 to 8 := 1;
    g_fifo_depth_log2   : positive range 6 to 16 := 9;  -- of each channel, in beats of 16 bytes
    g_outstanding_log2  : positive := 5   -- bursts on their way to or from memory, all channels
  );
  port (
    i_clk               : in  std_logic;
    i_reset             : in  std_logic;  -- synchronous, active high. For both see fifo_async.
    i_clk_flow          : in  std_logic;  -- of all signals from and to the router
    i_reset_flow        : in  std_logic;  -- synchronous, active high
    o_reset_blocks      : out std_logic;  -- with i_clk_flow: software resets the router and the blocks, see axi_sgdma_reset

    i_axil              : in  t_axil_to_slave;
    o_axil              : out t_axil_from_slave;
    o_irq               : out std_logic;  -- high as long as an enabled event is pending

    -- Memory. Bursts are INCR with 16 bytes a beat; all have the same ID.
    m_axi_awaddr        : out std_logic_vector(c_address_width-1 downto 0);
    m_axi_awlen         : out std_logic_vector(7 downto 0);
    m_axi_awvalid       : out std_logic;
    m_axi_awready       : in  std_logic;
    m_axi_wdata         : out t_beat;
    m_axi_wstrb         : out t_strobe;
    m_axi_wlast         : out std_logic;
    m_axi_wvalid        : out std_logic;
    m_axi_wready        : in  std_logic;
    m_axi_bresp         : in  std_logic_vector(1 downto 0);
    m_axi_bvalid        : in  std_logic;
    m_axi_bready        : out std_logic;
    m_axi_araddr        : out std_logic_vector(c_address_width-1 downto 0);
    m_axi_arlen         : out std_logic_vector(7 downto 0);
    m_axi_arvalid       : out std_logic;
    m_axi_arready       : in  std_logic;
    m_axi_rdata         : in  t_beat;
    m_axi_rresp         : in  std_logic_vector(1 downto 0);
    m_axi_rlast         : in  std_logic;
    m_axi_rvalid        : in  std_logic;
    m_axi_rready        : out std_logic;

    -- Packets from software, to the router, and what the router says about them
    o_streams           : out t_stream_array(0 to g_num_from_software-1);
    i_streams_ready     : in  std_logic_vector(0 to g_num_from_software-1);
    o_cancel            : out std_logic_vector(0 to g_num_from_software-1);
    i_waiting           : in  std_logic_vector(0 to g_num_from_software-1);
    i_drop              : in  std_logic_vector(0 to g_num_from_software-1);
    i_drop_reason       : in  t_drop_reason_array(0 to g_num_from_software-1);

    -- Packets to software
    i_streams           : in  t_stream_array(0 to g_num_to_software-1);
    o_streams_ready     : out std_logic_vector(0 to g_num_to_software-1)
  );
end entity;

architecture rtl of axi_sgdma_1_0 is

  constant c_id           : std_logic_vector(31 downto 0) := x"44535044";
  constant c_version      : std_logic_vector(31 downto 0) := x"00000001";

  constant c_num_channels : positive := g_num_from_software + g_num_to_software;

  function f_windows return integer_vector is
    variable windows : integer_vector(0 to c_num_channels) := (others => 0);
  begin
    for k in 0 to g_num_from_software-1 loop
      windows(1 + k) := 16 + k;
    end loop;
    for k in 0 to g_num_to_software-1 loop
      windows(1 + g_num_from_software + k) := 24 + k;
    end loop;
    return windows;
  end function;
  constant c_windows      : integer_vector(0 to c_num_channels) := f_windows;

  signal reset_n          : std_logic;
  signal to_registers     : t_axil_to_slave_array(0 to c_num_channels);  -- 0 is the global ones
  signal from_registers   : t_axil_from_slave_array(0 to c_num_channels);

  -- Channels from software come first
  signal control          : t_channel_control_array(0 to c_num_channels-1);
  signal status           : t_channel_status_array(0 to c_num_channels-1);
  signal waiting          : std_logic_vector(0 to c_num_channels-1) := (others => '0');
  signal drop             : std_logic_vector(0 to c_num_channels-1) := (others => '0');
  signal drop_reason      : t_drop_reason_array(0 to c_num_channels-1) := (others => c_drop_none);
  signal irq              : std_logic_vector(0 to c_num_channels-1);

  -- Reads: the rings of all channels, then the data of the channels from software
  constant c_num_reads    : positive := c_num_channels + g_num_from_software;
  signal read_requests    : t_memory_request_array(0 to c_num_reads-1);
  signal read_accept      : std_logic_vector(0 to c_num_reads-1);
  signal read_data        : t_read_data;
  signal read_data_valid  : std_logic_vector(0 to c_num_reads-1);

  signal write_requests   : t_memory_request_array(0 to g_num_to_software-1);
  signal write_accept     : std_logic_vector(0 to g_num_to_software-1);
  signal write_data       : t_write_data_array(0 to g_num_to_software-1);
  signal write_data_taken : std_logic_vector(0 to g_num_to_software-1);
  signal written          : std_logic_vector(0 to g_num_to_software-1);
  signal write_error      : std_logic;

  signal reset_start      : std_logic;  -- by software
  signal reset_bit        : std_logic;
  signal reset_write      : std_logic;
  signal reset_busy       : std_logic;
  signal halt             : std_logic;
  signal halted           : std_logic_vector(0 to c_num_channels-1);
  signal stopped          : std_logic_vector(0 to c_num_channels-1);

  signal irq_from         : std_logic_vector(7 downto 0) := (others => '0');
  signal irq_to           : std_logic_vector(7 downto 0) := (others => '0');

begin

  reset_n <= not i_reset;

  ------------------------------------------------------------------------------
  -- Registers
  ------------------------------------------------------------------------------
  decoder : entity dsp_coproc.axil_decoder_1_0
    generic map (g_windows => c_windows, g_window_log2 => 6)
    port map (
      i_clk    => i_clk,
      i_reset  => i_reset,
      i_master => i_axil,
      o_master => o_axil,
      o_slaves => to_registers,
      i_slaves => from_registers
    );

  global_registers : entity dsp_coproc.axi_sgdma_global_regs_1_0
    port map (
      aclk                     => i_clk,
      areset_n                 => reset_n,
      awvalid                  => to_registers(0).awvalid,
      awready                  => from_registers(0).awready,
      awaddr                   => to_registers(0).awaddr(4 downto 2),
      awprot                   => "000",
      wvalid                   => to_registers(0).wvalid,
      wready                   => from_registers(0).wready,
      wdata                    => to_registers(0).wdata,
      wstrb                    => to_registers(0).wstrb,
      bvalid                   => from_registers(0).bvalid,
      bready                   => to_registers(0).bready,
      bresp                    => from_registers(0).bresp,
      arvalid                  => to_registers(0).arvalid,
      arready                  => from_registers(0).arready,
      araddr                   => to_registers(0).araddr(4 downto 2),
      arprot                   => "000",
      rvalid                   => from_registers(0).rvalid,
      rready                   => to_registers(0).rready,
      rdata                    => from_registers(0).rdata,
      rresp                    => from_registers(0).rresp,
      id_i                     => c_id,
      version_i                => c_version,
      channels_from_software_i => std_logic_vector(to_unsigned(g_num_from_software, 8)),
      channels_to_software_i   => std_logic_vector(to_unsigned(g_num_to_software, 8)),
      irq_from_software_i      => irq_from,
      irq_to_software_i        => irq_to,
      reset_blocks_i           => reset_busy,
      reset_blocks_o           => reset_bit,
      reset_wr_o               => reset_write
    );
  reset_start <= reset_write and reset_bit;

  gen_registers : for k in 0 to c_num_channels-1 generate
    signal ring_base   : std_logic_vector(63 downto 0);
    signal irq_enable  : std_logic_vector(2 downto 0);
    signal irq_clear   : std_logic_vector(2 downto 0);
    signal irq_write   : std_logic;
    signal irq_pending : std_logic_vector(2 downto 0) := (others => '0');
    signal drop_count  : unsigned(15 downto 0) := (others => '0');
    signal last_drop   : t_drop_reason := c_drop_none;
  begin
    registers : entity dsp_coproc.axi_sgdma_channel_regs_1_0
      port map (
        aclk                        => i_clk,
        areset_n                    => reset_n,
        awvalid                     => to_registers(k + 1).awvalid,
        awready                     => from_registers(k + 1).awready,
        awaddr                      => to_registers(k + 1).awaddr(5 downto 2),
        awprot                      => "000",
        wvalid                      => to_registers(k + 1).wvalid,
        wready                      => from_registers(k + 1).wready,
        wdata                       => to_registers(k + 1).wdata,
        wstrb                       => to_registers(k + 1).wstrb,
        bvalid                      => from_registers(k + 1).bvalid,
        bready                      => to_registers(k + 1).bready,
        bresp                       => from_registers(k + 1).bresp,
        arvalid                     => to_registers(k + 1).arvalid,
        arready                     => from_registers(k + 1).arready,
        araddr                      => to_registers(k + 1).araddr(5 downto 2),
        arprot                      => "000",
        rvalid                      => from_registers(k + 1).rvalid,
        rready                      => to_registers(k + 1).rready,
        rdata                       => from_registers(k + 1).rdata,
        rresp                       => from_registers(k + 1).rresp,
        control_enable_o            => control(k).enable,
        control_discard_o           => control(k).discard,
        status_active_i             => status(k).active,
        status_waiting_i            => waiting(k),
        status_busy_i               => status(k).busy,
        status_error_i              => status(k).error,
        ring_base_o                 => ring_base,
        unsigned(ring_size_count_o) => control(k).ring_size,
        unsigned(tail_index_o)      => control(k).tail,
        head_index_i                => std_logic_vector(status(k).head),
        irq_enable_events_o         => irq_enable,
        irq_pending_events_i        => irq_pending,
        irq_pending_events_o        => irq_clear,
        irq_pending_wr_o            => irq_write,
        drop_count_count_i          => std_logic_vector(drop_count),
        drop_reason_reason_i        => last_drop,
        unsigned(max_wait_o)        => control(k).max_wait
      );
    control(k).halt      <= halt;
    halted(k)            <= status(k).halted;
    stopped(k)           <= status(k).stopped;
    control(k).ring_base <= unsigned(ring_base(c_address_width-1 downto 5)) & "00000";

    process (i_clk)
      variable pending : std_logic_vector(2 downto 0);
    begin
      if rising_edge(i_clk) then
        pending := irq_pending;
        if irq_write = '1' then
          pending := pending and not irq_clear;
        end if;
        -- An event in the same clock as the write that clears it is kept
        irq_pending <= pending or (drop(k) & status(k).irq_error & status(k).irq_done);
        irq(k)      <= or (irq_pending and irq_enable);
        if drop(k) = '1' then
          drop_count <= drop_count + 1;
          last_drop  <= drop_reason(k);
        end if;
        if i_reset = '1' then
          irq_pending <= (others => '0');
          irq(k)      <= '0';
          drop_count  <= (others => '0');
          last_drop   <= c_drop_none;
        end if;
      end if;
    end process;
  end generate;

  gen_irq_from : for k in 0 to g_num_from_software-1 generate
    irq_from(k) <= irq(k);
  end generate;
  gen_irq_to : for k in 0 to g_num_to_software-1 generate
    irq_to(k) <= irq(g_num_from_software + k);
  end generate;
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      o_irq <= (or irq_from) or (or irq_to);
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Reset by software
  ------------------------------------------------------------------------------
  software_reset : entity dsp_coproc.axi_sgdma_reset_1_0
    generic map (g_num_channels => c_num_channels)
    port map (
      i_clk          => i_clk,
      i_reset        => i_reset,
      i_start        => reset_start,
      o_busy         => reset_busy,
      o_halt         => halt,
      i_halted       => halted,
      i_stopped      => stopped,
      i_clk_flow     => i_clk_flow,
      i_reset_flow   => i_reset_flow,
      o_reset_blocks => o_reset_blocks
    );

  ------------------------------------------------------------------------------
  -- Channels
  ------------------------------------------------------------------------------
  gen_from_software : for k in 0 to g_num_from_software-1 generate
    channel : entity dsp_coproc.axi_sgdma_mm2s_1_0
      generic map (g_fifo_depth_log2 => g_fifo_depth_log2)
      port map (
        i_clk             => i_clk,
        i_reset           => i_reset,
        i_control         => control(k),
        o_status          => status(k),
        o_waiting         => waiting(k),
        o_drop            => drop(k),
        o_drop_reason     => drop_reason(k),
        o_ring_request    => read_requests(k),
        i_ring_accept     => read_accept(k),
        i_ring_data_valid => read_data_valid(k),
        o_request         => read_requests(c_num_channels + k),
        i_accept          => read_accept(c_num_channels + k),
        i_data_valid      => read_data_valid(c_num_channels + k),
        i_data            => read_data,
        i_clk_flow        => i_clk_flow,
        i_reset_flow      => i_reset_flow,
        i_reset_blocks    => o_reset_blocks,
        o_stream          => o_streams(k),
        i_stream_ready    => i_streams_ready(k),
        o_cancel          => o_cancel(k),
        i_waiting         => i_waiting(k),
        i_drop            => i_drop(k),
        i_drop_reason     => i_drop_reason(k)
      );
  end generate;

  gen_to_software : for k in 0 to g_num_to_software-1 generate
    channel : entity dsp_coproc.axi_sgdma_s2mm_1_0
      generic map (g_fifo_depth_log2 => g_fifo_depth_log2)
      port map (
        i_clk             => i_clk,
        i_reset           => i_reset,
        i_control         => control(g_num_from_software + k),
        o_status          => status(g_num_from_software + k),
        o_ring_request    => read_requests(g_num_from_software + k),
        i_ring_accept     => read_accept(g_num_from_software + k),
        i_ring_data_valid => read_data_valid(g_num_from_software + k),
        i_ring_data       => read_data,
        o_request         => write_requests(k),
        i_accept          => write_accept(k),
        o_data            => write_data(k),
        i_data_taken      => write_data_taken(k),
        i_written         => written(k),
        i_write_error     => write_error,
        i_clk_flow        => i_clk_flow,
        i_reset_flow      => i_reset_flow,
        i_reset_blocks    => o_reset_blocks,
        i_stream          => i_streams(k),
        o_stream_ready    => o_streams_ready(k)
      );
  end generate;

  ------------------------------------------------------------------------------
  -- Memory
  ------------------------------------------------------------------------------
  read : entity dsp_coproc.axi_sgdma_read_1_0
    generic map (g_num_requesters => c_num_reads, g_outstanding_log2 => g_outstanding_log2)
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      i_requests    => read_requests,
      o_accept      => read_accept,
      o_data        => read_data,
      o_data_valid  => read_data_valid,
      m_axi_araddr  => m_axi_araddr,
      m_axi_arlen   => m_axi_arlen,
      m_axi_arvalid => m_axi_arvalid,
      m_axi_arready => m_axi_arready,
      m_axi_rdata   => m_axi_rdata,
      m_axi_rresp   => m_axi_rresp,
      m_axi_rlast   => m_axi_rlast,
      m_axi_rvalid  => m_axi_rvalid,
      m_axi_rready  => m_axi_rready
    );

  write : entity dsp_coproc.axi_sgdma_write_1_0
    generic map (g_num_requesters => g_num_to_software, g_outstanding_log2 => g_outstanding_log2)
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      i_requests    => write_requests,
      o_accept      => write_accept,
      i_data        => write_data,
      o_data_taken  => write_data_taken,
      o_written     => written,
      o_error       => write_error,
      m_axi_awaddr  => m_axi_awaddr,
      m_axi_awlen   => m_axi_awlen,
      m_axi_awvalid => m_axi_awvalid,
      m_axi_awready => m_axi_awready,
      m_axi_wdata   => m_axi_wdata,
      m_axi_wstrb   => m_axi_wstrb,
      m_axi_wlast   => m_axi_wlast,
      m_axi_wvalid  => m_axi_wvalid,
      m_axi_wready  => m_axi_wready,
      m_axi_bresp   => m_axi_bresp,
      m_axi_bvalid  => m_axi_bvalid,
      m_axi_bready  => m_axi_bready
    );

end architecture;
