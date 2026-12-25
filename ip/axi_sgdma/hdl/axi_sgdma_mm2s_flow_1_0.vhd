--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_mm2s_flow_1_0
-- Description: The end of a DMA channel from software: takes its beats from the clock of the memory,
--              i_clk, to that of the router, i_clk_flow, and makes the stream of them there. Whole beats
--              cross, not samples, so that the stream can have a word in every clock of i_clk_flow.
--              Everything else that the channel and the router tell each other crosses here too.
--
-- Stopping: i_stop throws away the beats that are here, ends the packet that has started with the error
-- bit, and asks the router to drop one that waits for its route. i_stop and its copy that comes back
-- from i_clk_flow follow each other: no beat gets in before both are low again, so none of a new packet is
-- thrown away, and none of an old one comes out behind it.
--
-- o_idle: a level from i_clk_flow could be older than the last beat. So i_clk asks when all beats have been
-- taken, and takes the question back when it sends another one. The answer waits until the packet is out,
-- and the news that the router has dropped it is on the other side.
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
use dsp_coproc.pkg_axi_sgdma_1_0.all;

entity axi_sgdma_mm2s_flow_1_0 is
  port (
    -- With i_clk
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;  -- synchronous, active high. For both see fifo_async.

    i_beat         : in  t_beat;
    i_last_unit    : in  unsigned(1 downto 0);  -- the last 32 bits of the beat that are used
    i_last         : in  std_logic;             -- the packet ends with this beat
    i_valid        : in  std_logic;
    o_ready        : out std_logic;

    i_stop         : in  std_logic;             -- stays high until o_idle
    o_idle         : out std_logic;             -- all packets have left, and i_stop has done its work
    o_halted       : out std_logic;             -- i_stop has got to i_clk_flow, so no more beats go to the stream

    o_waiting      : out std_logic;             -- from the router
    o_drop         : out std_logic;             -- one clock for each packet
    o_drop_reason  : out t_drop_reason;

    -- With i_clk_flow
    i_clk_flow     : in  std_logic;
    i_reset_flow   : in  std_logic;  -- synchronous, active high
    i_reset_blocks : in  std_logic;  -- the router is in reset, and what is left of a packet here is gone too. Only with o_halted

    o_stream       : out t_stream;
    i_stream_ready : in  std_logic;

    o_cancel       : out std_logic;             -- the router must drop a packet that waits
    i_waiting      : in  std_logic;
    i_drop         : in  std_logic;             -- one clock for each packet
    i_drop_reason  : in  t_drop_reason
  );
end entity;

architecture rtl of axi_sgdma_mm2s_flow_1_0 is

  -- The names say where a signal is: those with _flow are with i_clk_flow
  signal beat_in          : std_logic_vector(c_beat_width+2 downto 0);
  signal beat_flow        : std_logic_vector(c_beat_width+2 downto 0);
  signal beat_valid       : std_logic;
  signal beat_ready       : std_logic;
  signal write            : std_logic;
  signal room             : std_logic;
  signal count            : unsigned(5 downto 0);

  signal stop_flow        : std_logic;
  signal stop_back        : std_logic;

  signal ask              : std_logic := '0';
  signal ask_flow         : std_logic;
  signal answer           : std_logic;
  signal answer_flow      : std_logic := '0';

  signal valid_flow       : std_logic;
  signal ready_flow       : std_logic;
  signal idle_flow        : std_logic;
  signal reset_unpack     : std_logic := '1';
  -- Clocks since the last word has left. The router says that it has dropped a packet up to 5 clocks after
  -- it has taken its last word. Up to 8 are possible here, so three more registers have room on the way.
  signal quiet_flow       : unsigned(2 downto 0) := (others => '0');
  signal drop_ready       : std_logic;
  signal drop_count_flow  : unsigned(6 downto 0);

begin

  ------------------------------------------------------------------------------
  -- Beats
  ------------------------------------------------------------------------------
  beat_in <= i_last & std_logic_vector(i_last_unit) & i_beat;
  write   <= i_valid and not i_stop and not stop_back;
  o_ready <= room and not i_stop and not stop_back;

  beats : entity dsp_coproc.fifo_async_1_0
    generic map (g_width => beat_in'length, g_depth_log2 => 5)
    port map (
      i_clk_in    => i_clk,
      i_reset_in  => i_reset,
      i_data      => beat_in,
      i_valid     => write,
      o_ready     => room,
      o_count     => count,
      i_clk_out   => i_clk_flow,
      i_reset_out => i_reset_flow,
      o_data      => beat_flow,
      o_valid     => beat_valid,
      i_ready     => beat_ready
    );

  valid_flow <= beat_valid and not stop_flow;
  beat_ready <= ready_flow or stop_flow;

  -- The router takes words also while it is in reset, so what is left in the unpacker would get out without a reset of its
  -- own. It has one so that this does not depend on the router.
  process (i_clk_flow)
  begin
    if rising_edge(i_clk_flow) then
      reset_unpack <= i_reset_flow or i_reset_blocks;
    end if;
  end process;

  unpack : entity dsp_coproc.axi_sgdma_unpack_1_0
    port map (
      i_clk          => i_clk_flow,
      i_reset        => reset_unpack,
      i_beat         => beat_flow(c_beat_width-1 downto 0),
      i_last_unit    => unsigned(beat_flow(c_beat_width+1 downto c_beat_width)),
      i_last         => beat_flow(c_beat_width+2),
      i_valid        => valid_flow,
      o_ready        => ready_flow,
      i_abort        => stop_flow,
      o_idle         => idle_flow,
      o_stream       => o_stream,
      i_stream_ready => i_stream_ready
    );

  ------------------------------------------------------------------------------
  -- Stop, and the question whether everything has left
  ------------------------------------------------------------------------------
  o_idle   <= ask and answer and (stop_back xnor i_stop);
  o_halted <= i_stop and stop_back;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if write = '1' and room = '1' then
        ask <= '0';
      elsif count = 0 and answer = '0' then
        ask <= '1';
      end if;
      if i_reset = '1' then
        ask <= '0';
      end if;
    end if;
  end process;

  process (i_clk_flow)
  begin
    if rising_edge(i_clk_flow) then
      if idle_flow = '0' or i_drop = '1' then
        quiet_flow <= (others => '0');
      elsif quiet_flow /= 7 then
        quiet_flow <= quiet_flow + 1;
      end if;
      answer_flow <= '1' when ask_flow = '1' and quiet_flow = 7 and i_drop = '0' and drop_count_flow = 0 else '0';
      if i_reset_flow = '1' then
        quiet_flow  <= (others => '0');
        answer_flow <= '0';
      end if;
    end if;
  end process;

  o_cancel <= stop_flow;

  to_flow : entity dsp_coproc.sync_bits_1_0
    generic map (g_width => 2)
    port map (
      i_clk_in  => i_clk,
      i_bits(0) => i_stop,
      i_bits(1) => ask,
      i_clk_out => i_clk_flow,
      o_bits(0) => stop_flow,
      o_bits(1) => ask_flow
    );

  from_flow : entity dsp_coproc.sync_bits_1_0
    generic map (g_width => 3)
    port map (
      i_clk_in  => i_clk_flow,
      i_bits(0) => stop_flow,
      i_bits(1) => answer_flow,
      i_bits(2) => i_waiting,
      i_clk_out => i_clk,
      o_bits(0) => stop_back,
      o_bits(1) => answer,
      o_bits(2) => o_waiting
    );

  ------------------------------------------------------------------------------
  -- Dropped packets
  ------------------------------------------------------------------------------
  -- It never gets full. Each drop is for at least one beat, and i_clk sends not more than one beat and takes one
  -- drop in each clock. So the most that can gather here are the beats that were in the FIFO above and in the
  -- unpacker when a packet before them stopped waiting, and those whose removal is not known on this side yet.
  drops : entity dsp_coproc.fifo_async_1_0
    generic map (g_width => i_drop_reason'length, g_depth_log2 => 6)
    port map (
      i_clk_in    => i_clk_flow,
      i_reset_in  => i_reset_flow,
      i_data      => i_drop_reason,
      i_valid     => i_drop,
      o_ready     => drop_ready,
      o_count     => drop_count_flow,
      i_clk_out   => i_clk,
      i_reset_out => i_reset,
      o_data      => o_drop_reason,
      o_valid     => o_drop,
      i_ready     => '1'
    );

  assert not (rising_edge(i_clk_flow) and i_drop = '1' and drop_ready = '0' and i_reset_flow = '0')
    report "a drop is lost" severity failure;
  assert not (rising_edge(i_clk_flow) and i_drop = '1' and answer_flow = '1' and i_reset_flow = '0')
    report "a drop comes too late for busy" severity failure;

  assert not (rising_edge(i_clk_flow) and i_reset_blocks = '1' and valid_flow = '1' and i_reset_flow = '0')
    report "the blocks are in reset while a packet goes to them" severity failure;

end architecture;
