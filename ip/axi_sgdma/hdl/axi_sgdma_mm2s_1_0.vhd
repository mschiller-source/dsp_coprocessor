--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_mm2s_1_0
-- Description: One DMA channel from software: reads packets from memory and sends them as a stream.
--              See pkg_axi_sgdma for the descriptors.
--
-- A burst is requested only when the FIFO has room for all of it, so data from memory never waits,
-- and a channel whose stream is stalled does not hold up the other channels.
--
-- The stream and the signals of the router belong to i_clk_flow, all others to i_clk.
-- axi_sgdma_mm2s_flow has all that is between the two.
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

entity axi_sgdma_mm2s_1_0 is
  generic (
    g_fifo_depth_log2  : positive range 6 to 16 := 9  -- beats of 16 bytes
  );
  port (
    i_clk              : in  std_logic;
    i_reset            : in  std_logic;  -- synchronous, active high

    i_control          : in  t_channel_control;
    o_status           : out t_channel_status;
    o_waiting          : out std_logic;  -- from the router
    o_drop             : out std_logic;
    o_drop_reason      : out t_drop_reason;

    o_ring_request     : out t_memory_request;
    i_ring_accept      : in  std_logic;
    i_ring_data_valid  : in  std_logic;
    o_request          : out t_memory_request;
    i_accept           : in  std_logic;
    i_data_valid       : in  std_logic;
    i_data             : in  t_read_data;

    i_clk_flow         : in  std_logic;
    i_reset_flow       : in  std_logic;  -- synchronous, active high
    i_reset_blocks     : in  std_logic;  -- the router and the blocks are in reset, and the channel is halted
    o_stream           : out t_stream;
    i_stream_ready     : in  std_logic;
    o_cancel           : out std_logic;  -- the router must drop a packet that waits for its route
    i_waiting          : in  std_logic;
    i_drop             : in  std_logic;
    i_drop_reason      : in  t_drop_reason
  );
end entity;

architecture rtl of axi_sgdma_mm2s_1_0 is

  constant c_depth        : positive := 2**g_fifo_depth_log2;

  type t_state is (s_stopped, s_buffer, s_burst, s_request, s_requested, s_drain, s_abort);
  signal state            : t_state := s_stopped;
  signal running          : std_logic;
  signal stopped          : std_logic;
  signal stop             : std_logic;
  signal error            : t_error := c_error_none;

  signal ring_idle        : std_logic;
  signal ring_error       : t_error;
  signal next_buffer      : t_buffer;
  signal next_valid       : std_logic;
  signal next_taken       : std_logic;

  -- The buffer that is read now
  signal address          : unsigned(c_address_width-1 downto 4);  -- of the next beat to request
  signal beats_left       : unsigned(27 downto 0);                 -- not requested yet
  signal last_unit        : unsigned(1 downto 0);
  signal last             : std_logic;
  signal interrupt        : std_logic;
  signal burst            : unsigned(4 downto 0);
  signal buffer_ends      : std_logic;                             -- with this burst
  signal request_valid    : std_logic := '0';

  signal room             : unsigned(g_fifo_depth_log2 downto 0) := to_unsigned(c_depth, g_fifo_depth_log2 + 1);
  signal bursts_open      : unsigned(5 downto 0) := (others => '0');  -- requested, data not complete

  -- What to do at the end of each burst that is on its way
  signal burst_info_in    : std_logic_vector(4 downto 0);
  signal burst_info       : std_logic_vector(4 downto 0);
  signal burst_done       : std_logic;
  signal at_buffer_end    : std_logic;
  signal data_valid       : std_logic;                             -- and no error so far

  signal fifo_reset       : std_logic;
  signal fifo_in          : std_logic_vector(c_beat_width+2 downto 0);
  signal fifo_out         : std_logic_vector(c_beat_width+2 downto 0);
  signal fifo_valid       : std_logic;
  signal fifo_ready       : std_logic;
  signal fifo_count       : unsigned(g_fifo_depth_log2 downto 0);
  signal flow_stop        : std_logic;
  signal flow_idle        : std_logic;
  signal flow_halted      : std_logic;

  signal active           : std_logic;
  signal busy             : std_logic;
  signal head             : unsigned(15 downto 0) := (others => '0');
  signal irq_done         : std_logic := '0';
  signal irq_error        : std_logic := '0';

  function f_burst(from_beat : unsigned; beats : unsigned) return unsigned is
    variable to_boundary : unsigned(4 downto 0);
  begin
    to_boundary := to_unsigned(c_burst_beats, 5) - from_beat;
    if beats < to_boundary then
      return beats(4 downto 0);
    end if;
    return to_boundary;
  end function;

begin

  running    <= '1' when state = s_buffer or state = s_burst or state = s_request or state = s_requested else '0';
  active     <= '1' when i_control.enable = '1' or state /= s_stopped else '0';
  busy       <= '1' when head /= i_control.tail or fifo_count /= 0 or flow_idle = '0' else '0';
  stopped    <= '1' when state = s_stopped else '0';
  o_status   <= (active    => active,
                 busy      => running and busy,
                 error     => error,
                 head      => head,
                 irq_done  => irq_done,
                 irq_error => irq_error,
                 halted    => flow_halted,
                 stopped   => stopped);
  stop       <= '1' when i_control.enable = '0' or error /= c_error_none else '0';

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
      i_data         => i_data,
      i_data_valid   => i_ring_data_valid,
      o_buffer       => next_buffer,
      o_buffer_valid => next_valid,
      i_buffer_taken => next_taken
    );

  next_taken <= '1' when state = s_buffer and next_valid = '1' and stop = '0' else '0';

  ------------------------------------------------------------------------------
  -- Requests
  ------------------------------------------------------------------------------
  o_request <= (valid   => request_valid,
                address => address & "0000",
                beats   => burst);

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      irq_error <= '0';

      case state is
        when s_stopped =>
          if i_control.enable = '1' and error = c_error_none and i_control.halt = '0' then
            state <= s_buffer;
          end if;
          if i_control.enable = '0' then
            error <= c_error_none;
          end if;

        when s_buffer =>
          if stop = '1' then
            state <= s_drain;
          elsif next_valid = '1' then
            address    <= next_buffer.address(c_address_width-1 downto 4);
            -- In beats, rounded up. Length 0 is refused below.
            beats_left <= next_buffer.length(31 downto 4) + (or next_buffer.length(3 downto 2));
            last_unit  <= next_buffer.length(3 downto 2) - 1;
            last       <= next_buffer.last;
            interrupt  <= next_buffer.interrupt;
            state      <= s_burst;
            if next_buffer.length = 0 or next_buffer.address(3 downto 0) /= 0
              or next_buffer.length(1 downto 0) /= 0
              or (next_buffer.length(3 downto 2) /= 0 and next_buffer.last = '0') then
              error     <= c_error_descriptor;
              irq_error <= '1';
              state     <= s_drain;
            end if;
          end if;

        when s_burst =>
          burst <= f_burst(address(7 downto 4), beats_left);
          state <= s_request;

        when s_request =>
          buffer_ends <= '1' when beats_left = burst else '0';
          if stop = '1' then
            state <= s_drain;
          elsif room >= c_burst_beats and bursts_open < 32 then
            request_valid <= '1';
            state         <= s_requested;
          end if;

        when s_requested =>
          if i_accept = '1' then
            request_valid <= '0';
            address       <= address + burst;
            beats_left    <= beats_left - burst;
            state         <= s_buffer when buffer_ends = '1' else s_burst;
          end if;

        when s_drain =>
          -- Whatever was requested still comes. fifo_reset throws it away.
          if bursts_open = 0 and ring_idle = '1' then
            state <= s_abort;
          end if;

        when s_abort =>
          -- A packet that has started gets its end
          if flow_idle = '1' then
            state <= s_stopped;
          end if;
      end case;

      if error = c_error_none and state /= s_stopped then
        if ring_error /= c_error_none then
          error     <= ring_error;
          irq_error <= '1';
        elsif i_data_valid = '1' and i_data.error = '1' then
          error     <= c_error_read;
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
        error         <= c_error_none;
        irq_error     <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Data
  ------------------------------------------------------------------------------
  burst_info_in <= buffer_ends & interrupt & last & std_logic_vector(last_unit);

  bursts : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => burst_info'length, g_depth_log2 => 5, g_ram_style => "distributed")
    port map (
      i_clk   => i_clk,
      i_reset => i_reset,
      i_data  => burst_info_in,
      i_valid => i_accept,
      o_ready => open,
      o_data  => burst_info,
      o_valid => open,
      i_ready => burst_done,
      o_count => open
    );

  burst_done    <= i_data_valid and i_data.last;
  at_buffer_end <= i_data.last and burst_info(4);

  -- Nothing is taken from the first error on. The channel may have to wait for the read master before it can stop, and data comes
  -- until then. So the packet is still open when the channel stops, and ends with the error flag.
  data_valid    <= i_data_valid and not i_data.error when error = c_error_none else '0';

  fifo_in(c_beat_width-1 downto 0)                <= i_data.data;
  fifo_in(c_beat_width+1 downto c_beat_width)     <= burst_info(1 downto 0) when at_buffer_end = '1' else "11";
  fifo_in(c_beat_width+2)                         <= burst_info(2) and at_buffer_end;

  -- From the moment the channel stops nothing goes to the stream any more
  fifo_reset <= i_reset or not running;

  data_fifo : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => fifo_in'length, g_depth_log2 => g_fifo_depth_log2, g_ram_style => "block")
    port map (
      i_clk   => i_clk,
      i_reset => fifo_reset,
      i_data  => fifo_in,
      i_valid => data_valid,
      o_ready => open,
      o_data  => fifo_out,
      o_valid => fifo_valid,
      i_ready => fifo_ready,
      o_count => fifo_count
    );

  process (i_clk)
    variable v_room : unsigned(room'range);
  begin
    if rising_edge(i_clk) then
      v_room := room;
      if i_accept = '1' then
        v_room := v_room - burst;
      end if;
      if fifo_valid = '1' and fifo_ready = '1' then
        v_room := v_room + 1;
      end if;
      room <= v_room;
      if i_accept = '1' and burst_done = '0' then
        bursts_open <= bursts_open + 1;
      elsif i_accept = '0' and burst_done = '1' then
        bursts_open <= bursts_open - 1;
      end if;

      -- Done with a buffer when all of it has been read: software can use it again
      irq_done <= '0';
      if data_valid = '1' and at_buffer_end = '1' and fifo_reset = '0' then
        head     <= (others => '0') when head = i_control.ring_size - 1 else head + 1;
        irq_done <= burst_info(3);
      end if;

      if state = s_stopped then
        room <= to_unsigned(c_depth, room'length);
        if error = c_error_none then  -- else head shows where it stopped, until enable is cleared
          head <= (others => '0');
        end if;
      end if;
      if i_reset = '1' then
        bursts_open <= (others => '0');
      end if;
    end if;
  end process;

  flow_stop <= not running;

  flow : entity dsp_coproc.axi_sgdma_mm2s_flow_1_0
    port map (
      i_clk          => i_clk,
      i_reset        => i_reset,
      i_beat         => fifo_out(c_beat_width-1 downto 0),
      i_last_unit    => unsigned(fifo_out(c_beat_width+1 downto c_beat_width)),
      i_last         => fifo_out(c_beat_width+2),
      i_valid        => fifo_valid,
      o_ready        => fifo_ready,
      i_stop         => flow_stop,
      o_idle         => flow_idle,
      o_halted       => flow_halted,
      o_waiting      => o_waiting,
      o_drop         => o_drop,
      o_drop_reason  => o_drop_reason,
      i_clk_flow     => i_clk_flow,
      i_reset_flow   => i_reset_flow,
      i_reset_blocks => i_reset_blocks,
      o_stream       => o_stream,
      i_stream_ready => i_stream_ready,
      o_cancel       => o_cancel,
      i_waiting      => i_waiting,
      i_drop         => i_drop,
      i_drop_reason  => i_drop_reason
    );

end architecture;
