--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_axi_sgdma_1_0
-- Description: Definitions for the scatter gather DMA: its descriptors, and what its parts tell
--              each other. dsp_coproc_python/sgdma_1_0.py has the same descriptors for software.
--
-- A descriptor is 32 bytes, four 64-bit little endian words:
--   0  buffer address
--   1  31:0 length of the buffer in bytes, 32 end of packet, 33 interrupt when done
--   2  written by the hardware, only for channels to software, when it is done with the buffer:
--      31:0 bytes written, 32 done, 33 end of packet, 34 saturated, 35 error, 36 start of packet
--   3  not used by the hardware
--
-- From software: a packet is one or more buffers, the last one with "end of packet". Buffers start at
--   a multiple of 16 bytes and are a multiple of 16 bytes long, but the last one of a packet can be any
--   multiple of 4 long. So the header and the samples can be in buffers of their own.
-- To software: each packet starts in a new buffer. "End of packet" in word 1 is not used. Buffers start
--   at a multiple of 256 bytes and are a multiple of 256 bytes long. Software gets a buffer when it is
--   full, when the packet ends, or when max_wait of the channel has passed. "Bytes written" is a multiple
--   of 4.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package pkg_axi_sgdma_1_0 is

  -- Memory port. Bursts are up to 16 beats and never cross a multiple of 256 bytes, so they never
  -- cross a 4 KB boundary, and fit AXI3 as well as AXI4.
  constant c_address_width : natural := 40;
  constant c_beat_bytes    : natural := 16;
  constant c_beat_width    : natural := 8 * c_beat_bytes;
  constant c_burst_beats   : natural := 16;
  subtype  t_address is unsigned(c_address_width-1 downto 0);
  subtype  t_beat is std_logic_vector(c_beat_width-1 downto 0);
  subtype  t_strobe is std_logic_vector(c_beat_bytes-1 downto 0);

  constant c_descriptor_bytes  : natural := 32;
  constant c_status_offset     : natural := 16;  -- of word 2

  constant c_status_done       : natural := 32;
  constant c_status_end        : natural := 33;
  constant c_status_saturated  : natural := 34;
  constant c_status_error      : natural := 35;
  constant c_status_start      : natural := 36;

  -- A part of the DMA that wants to read or write memory. valid stays high until the request is
  -- accepted. For a read there must be room for all of the data, and for a write all of the data must
  -- be there: nobody waits for data in the middle of a burst.
  type t_memory_request is record
    valid   : std_logic;
    address : t_address;
    beats   : unsigned(4 downto 0);  -- 1 to 16
  end record;
  type t_memory_request_array is array (natural range <>) of t_memory_request;
  constant c_no_request : t_memory_request := ('0', (others => '0'), (others => '0'));

  -- Data read from memory, the same for all; a valid of its own for each tells whose it is
  type t_read_data is record
    data  : t_beat;
    last  : std_logic;  -- of the burst
    error : std_logic;
  end record;

  type t_write_data is record
    data   : t_beat;
    strobe : t_strobe;
  end record;
  type t_write_data_array is array (natural range <>) of t_write_data;

  -- A buffer, from its descriptor
  type t_buffer is record
    descriptor : t_address;  -- where the descriptor is
    address    : t_address;
    length     : unsigned(31 downto 0);
    last       : std_logic;  -- end of packet
    interrupt  : std_logic;
  end record;

  -- A burst on its way to memory
  type t_burst_info is record
    last_beat : unsigned(3 downto 0);  -- number of beats - 1
    last_unit : unsigned(1 downto 0);  -- 32-bit units used in the last beat - 1
    last      : std_logic;             -- the packet ends here
    start     : std_logic;             -- the packet starts here
    saturated : std_logic;             -- with last
    error     : std_logic;             -- with last
    flush     : std_logic;             -- software gets the buffer now, full or not
    empty     : std_logic;             -- with flush: there is no burst, only that
  end record;
  constant c_burst_info_width : natural := 12;
  -- Beats of a channel to software that can still come when it has said that there is no more room. As many
  -- bursts, if each of them has one beat. By count it is up to 28 when i_clk_flow is much faster than i_clk,
  -- and up to 19 were seen in simulation.
  constant c_s2mm_in_flight   : natural := 32;
  function f_to_slv(info : t_burst_info) return std_logic_vector;
  function f_burst_info(bits : std_logic_vector(c_burst_info_width-1 downto 0)) return t_burst_info;

  subtype  t_error is std_logic_vector(2 downto 0);
  type     t_error_array is array (natural range <>) of t_error;
  constant c_error_none        : t_error := "000";
  constant c_error_read        : t_error := "001";
  constant c_error_write       : t_error := "010";
  constant c_error_descriptor  : t_error := "011";
  constant c_error_ring        : t_error := "100";
  constant c_error_reset       : t_error := "101";  -- see axi_sgdma_reset

  -- Settings of a channel from its registers, and halt from axi_sgdma_reset
  type t_channel_control is record
    halt      : std_logic;  -- stop with c_error_reset, and do not start
    enable    : std_logic;
    discard   : std_logic;
    ring_base : t_address;
    ring_size : unsigned(15 downto 0);
    tail      : unsigned(15 downto 0);
    max_wait  : unsigned(31 downto 0);
  end record;
  type t_channel_control_array is array (natural range <>) of t_channel_control;

  type t_channel_status is record
    active      : std_logic;
    busy        : std_logic;
    error       : t_error;
    head        : unsigned(15 downto 0);
    irq_done    : std_logic;  -- one clock
    irq_error   : std_logic;  -- one clock
    halted      : std_logic;  -- no word goes to the router or comes from it
    stopped     : std_logic;  -- completely
  end record;
  type t_channel_status_array is array (natural range <>) of t_channel_status;

  -- The next one of the bits that are set, in turn: the lowest one above last, or else the lowest
  function f_next_in_turn(bits : std_logic_vector; last : natural) return natural;

end package;

package body pkg_axi_sgdma_1_0 is

  function f_to_slv(info : t_burst_info) return std_logic_vector is
  begin
    return std_logic_vector(info.last_beat) & std_logic_vector(info.last_unit)
           & info.last & info.start & info.saturated & info.error & info.flush & info.empty;
  end function;

  function f_burst_info(bits : std_logic_vector(c_burst_info_width-1 downto 0)) return t_burst_info is
  begin
    return (last_beat => unsigned(bits(11 downto 8)),
            last_unit => unsigned(bits(7 downto 6)),
            last      => bits(5),
            start     => bits(4),
            saturated => bits(3),
            error     => bits(2),
            flush     => bits(1),
            empty     => bits(0));
  end function;

  function f_next_in_turn(bits : std_logic_vector; last : natural) return natural is
    alias    b      : std_logic_vector(0 to bits'length-1) is bits;
    variable lowest : natural range 0 to bits'length-1 := 0;
    variable above  : natural range 0 to bits'length-1 := 0;
    variable found  : boolean := false;
  begin
    for k in b'reverse_range loop
      if b(k) = '1' then
        lowest := k;
        if k > last then
          above := k;
          found := true;
        end if;
      end if;
    end loop;
    if found then
      return above;
    end if;
    return lowest;
  end function;

end package body;
