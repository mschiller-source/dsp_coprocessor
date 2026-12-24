--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_pack_cocotb_1_0
-- Description: Simulation only. axi_sgdma_pack with plain signals instead of records, for the
--              cocotb test dsp_coproc_python/cocotb_axi_sgdma_pack_1_0.py
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_axi_sgdma_1_0.all;

entity axi_sgdma_pack_cocotb_1_0 is
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;
    s_axis_tdata  : in  std_logic_vector(63 downto 0);
    s_axis_tuser  : in  std_logic_vector(2 downto 0);
    s_axis_tlast  : in  std_logic;
    s_axis_tvalid : in  std_logic;
    s_axis_tready : out std_logic;
    i_room        : in  std_logic;
    i_flush       : in  std_logic;
    o_beat        : out std_logic_vector(127 downto 0);
    o_beat_valid  : out std_logic;
    o_burst_valid : out std_logic;
    o_last_beat   : out std_logic_vector(3 downto 0);
    o_last_unit   : out std_logic_vector(1 downto 0);
    o_last        : out std_logic;
    o_start       : out std_logic;
    o_saturated   : out std_logic;
    o_error       : out std_logic;
    o_flush       : out std_logic;
    o_no_burst    : out std_logic;
    o_empty       : out std_logic;
    o_holding     : out std_logic
  );
end entity;

architecture sim of axi_sgdma_pack_cocotb_1_0 is
  signal burst : std_logic_vector(c_burst_info_width-1 downto 0);
  signal info  : t_burst_info;
begin

  dut : entity dsp_coproc.axi_sgdma_pack_1_0
    port map (
      i_clk          => i_clk,
      i_reset        => i_reset,
      i_stop         => '0',
      i_discard      => '0',
      o_between      => open,
      o_empty        => o_empty,
      o_holding      => o_holding,
      i_flush        => i_flush,
      i_stream.data  => s_axis_tdata,
      i_stream.user  => s_axis_tuser,
      i_stream.last  => s_axis_tlast,
      i_stream.valid => s_axis_tvalid,
      o_stream_ready => s_axis_tready,
      i_room         => i_room,
      o_beat         => o_beat,
      o_beat_valid   => o_beat_valid,
      o_burst        => burst,
      o_burst_valid  => o_burst_valid
    );

  info        <= f_burst_info(burst);
  o_last_beat <= std_logic_vector(info.last_beat);
  o_last_unit <= std_logic_vector(info.last_unit);
  o_last      <= info.last;
  o_start     <= info.start;
  o_saturated <= info.saturated;
  o_error     <= info.error;
  o_flush     <= info.flush;
  o_no_burst  <= info.empty;

end architecture;
