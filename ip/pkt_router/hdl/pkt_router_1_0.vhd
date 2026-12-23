--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_router_1_0
-- Description: Sends each packet from software through the blocks its header lists. Packets that
--              have no block in common run at the same time. See docs/requirements.md, "Routes".
--
-- A block must take each packet up to its TLAST, and end each packet it sends with one TLAST. It is
-- given to the next packet when the TLAST beats of all its inputs and outputs have passed.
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

entity pkt_router_1_0 is
  generic (
    g_num_packets       : positive;            -- streams of packets from software
    g_blocks            : t_block_ports_array  -- the blocks, and the ports each is connected to
  );
  port (
    i_clk               : in  std_logic;
    i_reset             : in  std_logic;  -- synchronous, active high

    i_packets           : in  t_stream_array(0 to g_num_packets-1);
    o_packets_ready     : out std_logic_vector(0 to g_num_packets-1);

    o_to_blocks         : out t_stream_array(0 to f_num_to_blocks(g_blocks)-1);
    i_to_blocks_ready   : in  std_logic_vector(0 to f_num_to_blocks(g_blocks)-1);
    i_from_blocks       : in  t_stream_array(0 to f_num_from_blocks(g_blocks)-1);
    o_from_blocks_ready : out std_logic_vector(0 to f_num_from_blocks(g_blocks)-1);

    -- For each stream of packets
    i_cancel            : in  std_logic_vector(0 to g_num_packets-1);  -- drop a packet that waits
    o_waiting           : out std_logic_vector(0 to g_num_packets-1);  -- for its blocks or partner
    o_drop              : out std_logic_vector(0 to g_num_packets-1);  -- one clock for each packet
    o_drop_reason       : out t_drop_reason_array(0 to g_num_packets-1)
  );
end entity;

architecture rtl of pkt_router_1_0 is

  constant c_num_from_blocks : positive := f_num_from_blocks(g_blocks);
  constant c_num_to_blocks   : positive := f_num_to_blocks(g_blocks);
  constant c_num_inputs      : positive := g_num_packets + c_num_from_blocks;

  signal requests      : t_route_request_array(0 to g_num_packets-1);
  signal hop           : unsigned(3 downto 0);
  signal start         : std_logic_vector(0 to g_num_packets-1);
  signal reject_packet : std_logic_vector(0 to g_num_packets-1);
  signal reject_reason : t_drop_reason;

  signal streams       : t_stream_array(0 to c_num_inputs-1);
  signal streams_ready : std_logic_vector(0 to c_num_inputs-1);
  signal connect       : std_logic;
  signal connect_drop  : std_logic;
  signal connect_from  : natural range 0 to c_num_inputs-1;
  signal connect_to    : natural range 0 to c_num_to_blocks-1;
  signal input_busy    : std_logic_vector(0 to c_num_inputs-1);
  signal output_busy   : std_logic_vector(0 to c_num_to_blocks-1);

begin

  gen_packets : for k in 0 to g_num_packets-1 generate
    ingress : entity dsp_coproc.pkt_router_ingress_1_0
      port map (
        i_clk           => i_clk,
        i_reset         => i_reset,
        i_packet        => i_packets(k),
        o_packet_ready  => o_packets_ready(k),
        o_stream        => streams(k),
        i_stream_ready  => streams_ready(k),
        o_request       => requests(k),
        i_hop           => hop,
        i_start         => start(k),
        i_reject        => reject_packet(k),
        i_reject_reason => reject_reason,
        o_drop          => o_drop(k),
        o_drop_reason   => o_drop_reason(k)
      );
    o_waiting(k) <= requests(k).waiting;
  end generate;

  control : entity dsp_coproc.pkt_router_control_1_0
    generic map (g_num_packets => g_num_packets, g_blocks => g_blocks)
    port map (
      i_clk           => i_clk,
      i_reset         => i_reset,
      i_requests      => requests,
      i_cancel        => i_cancel,
      o_hop           => hop,
      o_start         => start,
      o_reject        => reject_packet,
      o_reject_reason => reject_reason,
      o_connect       => connect,
      o_connect_drop  => connect_drop,
      o_input         => connect_from,
      o_output        => connect_to,
      i_input_busy    => input_busy,
      i_output_busy   => output_busy
    );

  gen_from_blocks : for k in 0 to c_num_from_blocks-1 generate
    streams(g_num_packets + k) <= i_from_blocks(k);
    o_from_blocks_ready(k)     <= streams_ready(g_num_packets + k);
  end generate;

  crossbar : entity dsp_coproc.axis_crossbar_1_0
    generic map (g_num_inputs => c_num_inputs, g_num_outputs => c_num_to_blocks)
    port map (
      i_clk          => i_clk,
      i_reset        => i_reset,
      i_streams      => streams,
      o_ready        => streams_ready,
      o_streams      => o_to_blocks,
      i_ready        => i_to_blocks_ready,
      i_connect      => connect,
      i_connect_drop => connect_drop,
      i_input        => connect_from,
      i_output       => connect_to,
      o_input_busy   => input_busy,
      o_output_busy  => output_busy
    );

end architecture;
