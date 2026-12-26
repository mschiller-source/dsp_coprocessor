--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_s2mm_1_0
-- Description: One DMA channel to software: writes the packets of a stream to buffers in memory.
--              See pkg_axi_sgdma for the descriptors.
--
-- A burst is requested only when all of it is in the FIFO. The status of a buffer is written after
-- the memory has confirmed all of its data, so software that sees "done" also sees the data.
-- Without a buffer the stream waits; nothing is lost.
--
-- Software gets a buffer when it is full or the packet ends. So that rare data, such as detections, does
-- not wait for that for long, max_wait limits the time: when it is over, axi_sgdma_pack puts out what it
-- holds, and marks the burst with "flush". That mark comes through the FIFO in its place, and when all
-- data before it is in memory software gets the buffer.
--
-- The stream belongs to i_clk_flow, all other signals to i_clk. axi_sgdma_s2mm_flow has all that is
-- between the two, and axi_sgdma_pack.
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

entity axi_sgdma_s2mm_1_0 is
  generic (
    g_fifo_depth_log2  : positive range 6 to 16 := 9  -- beats of 16 bytes, more than c_s2mm_in_flight
  );
  port (
    i_clk              : in  std_logic;
    i_reset            : in  std_logic;  -- synchronous, active high

    i_control          : in  t_channel_control;
    o_status           : out t_channel_status;

    o_ring_request     : out t_memory_request;
    i_ring_accept      : in  std_logic;
    i_ring_data_valid  : in  std_logic;
    i_ring_data        : in  t_read_data;

    o_request          : out t_memory_request;
    i_accept           : in  std_logic;
    o_data             : out t_write_data;
    i_data_taken       : in  std_logic;
    i_written          : in  std_logic;
    i_write_error      : in  std_logic;  -- with i_written

    i_clk_flow         : in  std_logic;
    i_reset_flow       : in  std_logic;  -- synchronous, active high
    i_reset_blocks     : in  std_logic;  -- the router and the blocks are in reset, and the channel is halted
    i_stream           : in  t_stream;
    o_stream_ready     : out std_logic
  );
end entity;

architecture rtl of axi_sgdma_s2mm_1_0 is

  constant c_info_depth_log2 : positive := 6;  -- of the FIFO of bursts

  type t_state is (s_stopped, s_buffer, s_burst, s_requested, s_written, s_status, s_status_written, s_drain);
  signal state         : t_state := s_stopped;
  signal running       : std_logic;
  signal stopped       : std_logic;
  signal stop          : std_logic;
  signal error         : t_error := c_error_none;

  signal ring_idle     : std_logic;
  signal ring_error    : t_error;
  signal next_buffer   : t_buffer;
  signal next_valid    : std_logic;
  signal next_taken    : std_logic;

  -- The buffer that is written now
  signal descriptor    : t_address;
  signal address       : unsigned(c_address_width-1 downto 8);  -- of the next burst
  signal bursts_left   : unsigned(23 downto 0);                 -- that fit in the buffer
  signal interrupt     : std_logic;
  signal bytes         : unsigned(31 downto 0);
  signal first         : t_burst_info;
  signal final         : t_burst_info;
  signal request_valid : std_logic := '0';
  signal request_beats : unsigned(4 downto 0);
  signal is_status     : std_logic := '0';                      -- the request is for the status word
  signal status_word   : t_word;
  signal bursts_open   : unsigned(5 downto 0) := (others => '0');

  signal pack_stop     : std_logic;
  signal pack_stopped  : std_logic;
  signal pack_empty    : std_logic;
  signal pack_holding  : std_logic;
  signal room          : std_logic := '0';
  signal beat          : t_beat;
  signal beat_valid    : std_logic;
  signal beat_ready    : std_logic;  -- always, because of room: only the assertions look
  signal burst         : std_logic_vector(c_burst_info_width-1 downto 0);
  signal burst_valid   : std_logic;
  signal burst_ready   : std_logic;

  signal fifo_reset    : std_logic;
  signal fifo_data     : t_beat;
  signal fifo_valid    : std_logic;
  signal fifo_ready    : std_logic;
  signal fifo_count    : unsigned(g_fifo_depth_log2 downto 0);
  signal next_beat     : t_beat;
  signal next_beat_valid : std_logic := '0';
  signal next_beat_taken : std_logic;
  signal info_out      : std_logic_vector(c_burst_info_width-1 downto 0);
  signal info          : t_burst_info;
  signal info_valid    : std_logic;
  signal info_taken    : std_logic;
  signal info_count    : unsigned(c_info_depth_log2 downto 0);

  -- How long there has been data that software does not have
  signal holding       : std_logic := '0';
  signal elapsed       : unsigned(31 downto 0) := (others => '0');
  signal flush         : std_logic := '0';  -- one clock
  signal flush_open    : std_logic := '0';  -- its mark has not come out of the FIFO

  signal active        : std_logic;
  signal busy          : std_logic;
  signal head          : unsigned(15 downto 0) := (others => '0');
  signal irq_done      : std_logic := '0';
  signal irq_error     : std_logic := '0';

begin

  running  <= '0' when state = s_stopped or state = s_drain else '1';
  active   <= '1' when i_control.enable = '1' or state /= s_stopped else '0';
  -- A packet that ends exactly with a buffer is done when the status of that buffer is
  busy     <= '1' when pack_empty = '0' or info_count /= 0 or fifo_count /= 0 or next_beat_valid = '1'
              or (state /= s_buffer and state /= s_burst) or bytes /= 0 else '0';
  stop     <= '1' when i_control.enable = '0' or error /= c_error_none else '0';
  stopped  <= '1' when state = s_stopped else '0';
  o_status <= (active    => active,
               busy      => running and busy,
               error     => error,
               head      => head,
               irq_done  => irq_done,
               irq_error => irq_error,
               halted    => pack_stopped,
               stopped   => stopped);

  ring : entity dsp_coproc.axi_sgdma_ring_1_0
    port map (
      i_clk          => i_clk,
      i_reset        => i_reset,
      i_run          => running,
      i_ring_base    => i_control.ring_base,
      i_ring_size    => i_control.ring_size,
      i_tail         => i_control.tail,
      o_idle         => ring_idle,
      o_error        => ring_error,
      o_request      => o_ring_request,
      i_accept       => i_ring_accept,
      i_data         => i_ring_data,
      i_data_valid   => i_ring_data_valid,
      o_buffer       => next_buffer,
      o_buffer_valid => next_valid,
      i_buffer_taken => next_taken
    );

  next_taken <= '1' when state = s_buffer and next_valid = '1' and stop = '0' else '0';

  ------------------------------------------------------------------------------
  -- Data from the stream
  ------------------------------------------------------------------------------
  pack_stop <= not running;

  flow : entity dsp_coproc.axi_sgdma_s2mm_flow_1_0
    port map (
      i_clk          => i_clk,
      i_reset        => i_reset,
      i_stop         => pack_stop,
      i_discard      => i_control.discard,
      o_stopped      => pack_stopped,
      o_empty        => pack_empty,
      o_holding      => pack_holding,
      i_flush        => flush,
      i_room         => room,
      o_beat         => beat,
      o_beat_valid   => beat_valid,
      o_burst        => burst,
      o_burst_valid  => burst_valid,
      i_clk_flow     => i_clk_flow,
      i_reset_flow   => i_reset_flow,
      i_reset_blocks => i_reset_blocks,
      i_stream       => i_stream,
      o_stream_ready => o_stream_ready
    );

  -- Not in s_drain: the write master may still take data for a burst it has accepted
  fifo_reset <= '1' when i_reset = '1' or state = s_stopped else '0';

  data_fifo : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => c_beat_width, g_depth_log2 => g_fifo_depth_log2, g_ram_style => "block")
    port map (
      i_clk   => i_clk,
      i_reset => fifo_reset,
      i_data  => beat,
      i_valid => beat_valid,
      o_ready => beat_ready,
      o_data  => fifo_data,
      o_valid => fifo_valid,
      i_ready => fifo_ready,
      o_count => fifo_count
    );

  -- A register behind the FIFO: its block RAM takes a large part of the clock to its output. Vivado puts it
  -- into the RAM. It is full by the time a burst is requested.
  fifo_ready <= not next_beat_valid or next_beat_taken;
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if fifo_ready = '1' then
        next_beat       <= fifo_data;
        next_beat_valid <= fifo_valid;
      end if;
      if fifo_reset = '1' then
        next_beat_valid <= '0';
      end if;
    end if;
  end process;

  burst_fifo : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => c_burst_info_width, g_depth_log2 => c_info_depth_log2, g_ram_style => "distributed")
    port map (
      i_clk   => i_clk,
      i_reset => fifo_reset,
      i_data  => burst,
      i_valid => burst_valid,
      o_ready => burst_ready,
      o_data  => info_out,
      o_valid => info_valid,
      i_ready => info_taken,
      o_count => info_count
    );

  assert not (rising_edge(i_clk) and fifo_reset = '0' and beat_valid = '1' and beat_ready = '0')
    report "a beat is lost" severity failure;
  assert not (rising_edge(i_clk) and fifo_reset = '0' and burst_valid = '1' and burst_ready = '0')
    report "a burst is lost" severity failure;

  info       <= f_burst_info(info_out);
  -- An empty one is no burst. It must not wait for a buffer: then the channel would be busy without data.
  info_taken <= '1' when (state = s_requested and i_accept = '1')
                or ((state = s_buffer or state = s_burst) and info_valid = '1' and info.empty = '1') else '0';
  next_beat_taken <= i_data_taken and not is_status;

  o_data.data   <= x"0000000000000000" & status_word when is_status = '1' else next_beat;
  o_data.strobe <= x"00FF"                           when is_status = '1' else x"FFFF";

  o_request.valid   <= request_valid;
  -- Descriptors are at multiples of their size, so the offset needs no adder
  o_request.address <= descriptor(c_address_width-1 downto 5) & to_unsigned(c_status_offset, 5) when is_status = '1'
                       else address & x"00";
  o_request.beats   <= request_beats;

  ------------------------------------------------------------------------------
  -- Buffers
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      irq_done  <= '0';
      irq_error <= '0';
      room      <= '1' when fifo_count < 2**g_fifo_depth_log2 - c_s2mm_in_flight
                   and info_count < 2**c_info_depth_log2 - c_s2mm_in_flight else '0';

      -- The buffer that is written counts until it is handed over
      holding <= '1' when pack_holding = '1' or fifo_count /= 0 or next_beat_valid = '1'
                 or ((state = s_burst or state = s_requested) and bytes /= 0) else '0';
      flush   <= '0';
      if running = '0' or holding = '0' or flush_open = '1' or i_control.max_wait = 0 then
        elapsed    <= (others => '0');
      elsif elapsed >= i_control.max_wait then
        elapsed    <= (others => '0');
        flush      <= '1';
        flush_open <= '1';
      else
        elapsed    <= elapsed + 1;
      end if;
      if running = '0' or (info_taken = '1' and info.flush = '1') then
        flush_open <= '0';
      end if;

      case state is
        when s_stopped =>
          bytes <= (others => '0');
          if error = c_error_none then  -- else head shows where it stopped, until enable is cleared
            head <= (others => '0');
          end if;
          if i_control.enable = '1' and error = c_error_none and pack_stopped = '1' and i_control.halt = '0' then
            state <= s_buffer;
          end if;
          if i_control.enable = '0' then
            error <= c_error_none;
          end if;

        when s_buffer =>
          is_status <= '0';
          bytes     <= (others => '0');
          if stop = '1' then
            state <= s_drain;
          elsif next_valid = '1' then
            descriptor  <= next_buffer.descriptor;
            address     <= next_buffer.address(c_address_width-1 downto 8);
            bursts_left <= next_buffer.length(31 downto 8);
            interrupt   <= next_buffer.interrupt;
            state       <= s_burst;
            if next_buffer.length = 0 or next_buffer.length(7 downto 0) /= 0
              or next_buffer.address(7 downto 0) /= 0 then
              error     <= c_error_descriptor;
              irq_error <= '1';
              state     <= s_drain;
            end if;
          end if;

        when s_burst =>
          request_beats <= resize(info.last_beat, 5) + 1;
          if stop = '1' then
            state <= s_drain;
          elsif info_valid = '1' and info.empty = '1' then
            if bytes /= 0 then
              final <= info;
              state <= s_written;
            end if;
          elsif info_valid = '1' then
            request_valid <= '1';
            state         <= s_requested;
          end if;

        when s_requested =>
          if i_accept = '1' then
            request_valid <= '0';
            address       <= address + 1;
            bursts_left   <= bursts_left - 1;
            bytes         <= bytes + (info.last_beat & "0000") + ((resize(info.last_unit, 3) + 1) & "00");
            final         <= info;
            if bytes = 0 then
              first <= info;
            end if;
            if info.last = '1' or info.flush = '1' or bursts_left = 1 then
              elapsed <= (others => '0');
              state   <= s_written;
            else
              state   <= s_burst;
            end if;
          end if;

        when s_written =>
          status_word                     <= (others => '0');
          status_word(31 downto 0)        <= std_logic_vector(bytes);
          status_word(c_status_done)      <= '1';
          status_word(c_status_end)       <= final.last;
          status_word(c_status_saturated) <= final.saturated;
          status_word(c_status_error)     <= final.error;
          status_word(c_status_start)     <= first.start;
          request_beats                   <= to_unsigned(1, 5);
          if bursts_open = 0 then
            if error /= c_error_none then
              state <= s_drain;
            else
              is_status     <= '1';
              request_valid <= '1';
              state         <= s_status;
            end if;
          end if;

        when s_status =>
          if i_accept = '1' then
            request_valid <= '0';
            state         <= s_status_written;
          end if;

        when s_status_written =>
          if i_written = '1' then
            if i_write_error = '1' then
              state <= s_drain;
            else
              head     <= (others => '0') when head = i_control.ring_size - 1 else head + 1;
              irq_done <= interrupt or final.last or final.flush;
              bytes    <= (others => '0');
              state    <= s_buffer;
            end if;
          end if;

        when s_drain =>
          if bursts_open = 0 and ring_idle = '1' then
            is_status <= '0';
            state     <= s_stopped;
          end if;
      end case;

      if i_accept = '1' and i_written = '0' then
        bursts_open <= bursts_open + 1;
      elsif i_accept = '0' and i_written = '1' then
        bursts_open <= bursts_open - 1;
      end if;

      if error = c_error_none and state /= s_stopped then
        if ring_error /= c_error_none then
          error     <= ring_error;
          irq_error <= '1';
        elsif i_written = '1' and i_write_error = '1' then
          error     <= c_error_write;
          irq_error <= '1';
        end if;
      end if;
      if error = c_error_none and i_control.halt = '1' and i_control.enable = '1' then
        error     <= c_error_reset;
        irq_error <= '1';
      end if;

      if i_reset = '1' then
        state         <= s_stopped;
        request_valid <= '0';
        is_status     <= '0';
        error         <= c_error_none;
        bursts_open   <= (others => '0');
        irq_done      <= '0';
        irq_error     <= '0';
        room          <= '0';
        flush         <= '0';
        flush_open    <= '0';
      end if;
    end if;
  end process;

end architecture;
