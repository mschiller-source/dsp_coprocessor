--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_s2mm_flow_1_0
-- Description: The start of a DMA channel to software: makes beats from the stream of the router, with
--              i_clk_flow, and takes them to the clock of the memory, i_clk. Whole beats cross, not
--              samples, so that the stream can have a word in every clock of i_clk_flow. A burst crosses
--              together with its last beat, so their order stays the same.
--
-- Stopping: i_stop and the answer to it follow each other. When o_stopped is high nothing comes out any
-- more: axi_sgdma_pack has stopped, and i_clk has taken all beats. When i_stop ends, axi_sgdma_pack
-- goes on by itself as soon as no packet is left half.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;
use dsp_coproc.pkg_axi_sgdma_1_0.all;

entity axi_sgdma_s2mm_flow_1_0 is
  port (
    -- With i_clk
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;  -- synchronous, active high. For both see fifo_async.

    -- The rest of a packet that has started is thrown away, and with i_discard whole packets are too; without
    -- it a new packet waits. Until o_stopped beats can still come.
    i_stop         : in  std_logic;             -- stays high until o_stopped
    i_discard      : in  std_logic;
    o_stopped      : out std_logic;
    o_empty        : out std_logic;             -- no packet has started, and nothing is on its way through
    o_holding      : out std_logic;             -- there is data here

    i_flush        : in  std_logic;             -- one clock, and not again before the answer
    i_room         : in  std_logic;             -- for c_s2mm_in_flight more beats, and as many bursts
    o_beat         : out t_beat;
    o_beat_valid   : out std_logic;
    o_burst        : out std_logic_vector(c_burst_info_width-1 downto 0);
    o_burst_valid  : out std_logic;             -- with the last beat of each burst, or later if it has "flush"

    -- With i_clk_flow
    i_clk_flow     : in  std_logic;
    i_reset_flow   : in  std_logic;  -- synchronous, active high
    i_reset_blocks : in  std_logic;  -- the router is in reset, and what is left of a packet here is gone too. Only with o_stopped

    i_stream       : in  t_stream;
    o_stream_ready : out std_logic
  );
end entity;

architecture rtl of axi_sgdma_s2mm_flow_1_0 is

  -- The names say where a signal is: those with _flow are with i_clk_flow
  signal request         : std_logic := '1';  -- to stop
  signal request_flow    : std_logic;
  signal stop_flow       : std_logic := '1';
  signal stopped_flow    : std_logic := '0';
  signal stopped         : std_logic;

  signal discard_flow    : std_logic;
  signal flush           : std_logic := '0';  -- changes for each flush
  signal flush_flow      : std_logic;
  signal flush_last_flow : std_logic := '0';
  signal flush_now_flow  : std_logic := '0';
  signal room_flow       : std_logic;
  signal go_flow         : std_logic := '0';

  signal reset_pack      : std_logic := '1';
  signal between_flow    : std_logic;
  signal pack_empty_flow : std_logic;
  signal holding_flow    : std_logic;
  signal empty_flow      : std_logic := '0';
  signal data_flow       : std_logic := '0';  -- in the FIFO
  signal held_flow       : std_logic := '0';
  signal held            : std_logic;

  signal beat_flow       : t_beat;
  signal beat_valid_flow : std_logic;
  signal burst_flow      : std_logic_vector(o_burst'range);
  signal burst_valid_flow : std_logic;
  signal write_flow      : std_logic;
  signal ready_flow      : std_logic;
  signal count_flow      : unsigned(5 downto 0);
  signal word_flow       : std_logic_vector(c_beat_width + c_burst_info_width + 1 downto 0);
  signal word            : std_logic_vector(word_flow'range);
  signal word_valid      : std_logic;

begin

  ------------------------------------------------------------------------------
  -- Stop
  ------------------------------------------------------------------------------
  o_stopped <= i_stop and request and stopped;
  -- Not until the start has arrived there: before that the answer can be an old one, and a flush would get lost
  o_holding <= held and not stopped;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      -- Each change waits for the answer to the one before
      if request /= i_stop and request = stopped then
        request <= i_stop;
      end if;
      if i_flush = '1' then
        flush <= not flush;
      end if;
      if i_reset = '1' then
        request <= '1';
        flush   <= '0';
      end if;
    end if;
  end process;

  process (i_clk_flow)
  begin
    if rising_edge(i_clk_flow) then
      if request_flow = '1' then
        stop_flow <= '1';
      elsif between_flow = '1' then
        stop_flow <= '0';
      end if;
      stopped_flow    <= '1' when request_flow = '1' and stop_flow = '1' and count_flow = 0 else '0';

      flush_last_flow <= flush_flow;
      flush_now_flow  <= flush_flow xor flush_last_flow;
      -- Half of the FIFO is for what is still in axi_sgdma_pack when it gets the word to wait
      go_flow         <= '1' when room_flow = '1' and count_flow < c_s2mm_in_flight/2 else '0';

      -- What is thrown away does not count
      empty_flow      <= '1' when stop_flow = '1' or (pack_empty_flow = '1' and count_flow = 0) else '0';
      -- The empty answer to a flush is no data. With a short max_wait it would be the reason for the next flush.
      if write_flow = '1' and f_burst_info(burst_flow).empty = '0' then
        data_flow     <= '1';
      elsif count_flow = 0 then
        data_flow     <= '0';
      end if;
      held_flow       <= holding_flow or data_flow;

      if i_reset_flow = '1' then
        stop_flow       <= '1';
        stopped_flow    <= '0';
        flush_last_flow <= '0';
        flush_now_flow  <= '0';
        go_flow         <= '0';
      end if;
    end if;
  end process;

  to_flow : entity dsp_coproc.sync_bits_1_0
    generic map (g_width => 4)
    port map (
      i_clk_in  => i_clk,
      i_bits(0) => request,
      i_bits(1) => i_discard,
      i_bits(2) => flush,
      i_bits(3) => i_room,
      i_clk_out => i_clk_flow,
      o_bits(0) => request_flow,
      o_bits(1) => discard_flow,
      o_bits(2) => flush_flow,
      o_bits(3) => room_flow
    );

  from_flow : entity dsp_coproc.sync_bits_1_0
    generic map (g_width => 3)
    port map (
      i_clk_in  => i_clk_flow,
      i_bits(0) => stopped_flow,
      i_bits(1) => empty_flow,
      i_bits(2) => held_flow,
      i_clk_out => i_clk,
      o_bits(0) => stopped,
      o_bits(1) => o_empty,
      o_bits(2) => held
    );

  ------------------------------------------------------------------------------
  -- Beats
  ------------------------------------------------------------------------------
  process (i_clk_flow)
  begin
    if rising_edge(i_clk_flow) then
      reset_pack <= i_reset_flow or i_reset_blocks;
    end if;
  end process;

  pack : entity dsp_coproc.axi_sgdma_pack_1_0
    port map (
      i_clk          => i_clk_flow,
      i_reset        => reset_pack,
      i_stop         => stop_flow,
      i_discard      => discard_flow,
      o_between      => between_flow,
      o_empty        => pack_empty_flow,
      o_holding      => holding_flow,
      i_flush        => flush_now_flow,
      i_stream       => i_stream,
      o_stream_ready => o_stream_ready,
      i_room         => go_flow,
      o_beat         => beat_flow,
      o_beat_valid   => beat_valid_flow,
      o_burst        => burst_flow,
      o_burst_valid  => burst_valid_flow
    );

  write_flow <= (beat_valid_flow or burst_valid_flow) and not stop_flow;
  word_flow  <= burst_valid_flow & beat_valid_flow & burst_flow & beat_flow;

  beats : entity dsp_coproc.fifo_async_1_0
    generic map (g_width => word'length, g_depth_log2 => 5)
    port map (
      i_clk_in    => i_clk_flow,
      i_reset_in  => i_reset_flow,
      i_data      => word_flow,
      i_valid     => write_flow,
      o_ready     => ready_flow,
      o_count     => count_flow,
      i_clk_out   => i_clk,
      i_reset_out => i_reset,
      o_data      => word,
      o_valid     => word_valid,
      i_ready     => '1'
    );

  o_beat        <= word(o_beat'range);
  o_burst       <= word(c_beat_width + c_burst_info_width-1 downto c_beat_width);
  o_beat_valid  <= word_valid and word(word'high-1);
  o_burst_valid <= word_valid and word(word'high);

  assert not (rising_edge(i_clk_flow) and write_flow = '1' and ready_flow = '0' and i_reset_flow = '0')
    report "a beat is lost" severity failure;

  assert not (rising_edge(i_clk_flow) and i_reset_blocks = '1' and stop_flow = '0' and i_reset_flow = '0')
    report "the blocks are in reset while a packet comes from them" severity failure;

end architecture;
