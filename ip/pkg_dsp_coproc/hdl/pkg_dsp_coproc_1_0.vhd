--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_dsp_coproc_1_0
-- Description: Definitions every block shares: the stream width and the packet header.
--
-- The packet header is explained in docs/requirements.md. dsp_coproc_python/packet_1_0.py is the
-- same definition for software; ip/pkg_dsp_coproc/testbench checks that the two agree.
--
-- Time and frequency are encoded as in VITA 49.2, so they convert to and from it without loss.
-- The packet as a whole is not VITA 49.2: the list of blocks and their settings is our own.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package pkg_dsp_coproc_1_0 is

  -- One stream beat: a complex sample, I in bits 31:0 and Q in bits 63:32, a header word, or a result of
  -- another kind
  constant c_word_width         : natural := 64;
  subtype  t_word is std_logic_vector(c_word_width-1 downto 0);
  type     t_word_array is array (natural range <>) of t_word;

  -- TUSER
  constant c_tuser_header       : natural := 0;  -- not a sample: a header word, or a result like a detection
  constant c_tuser_saturated    : natural := 1;  -- with TLAST: a block saturated in this packet
  constant c_tuser_error        : natural := 2;  -- with TLAST: a block found an error in this packet
  constant c_tuser_width        : natural := 3;

  -- An AXI stream between blocks, without its TREADY, which goes the other way
  type t_stream is record
    data  : t_word;
    user  : std_logic_vector(c_tuser_width-1 downto 0);
    last  : std_logic;
    valid : std_logic;
  end record;
  type t_stream_array is array (natural range <>) of t_stream;
  constant c_stream_idle        : t_stream := ((others => '0'), (others => '0'), '0', '0');

  -- Packet header:
  --   c_common_words words   the same for every packet
  --   one word for each hop  a block on the route, where its outputs go, and where its settings are
  --   the settings           as many words for each block as that block defines
  -- A block is on a route at most once, so it finds its hop by its block number, and the hop says
  -- where its settings are. It needs to know nothing about other blocks. No block changes the common
  -- words or the hops. A block can write into its own settings, see pkt_shell.
  constant c_header_magic       : std_logic_vector(15 downto 0) := x"D5C0";
  constant c_header_version     : natural := 1;
  constant c_max_hops           : natural := 16;
  constant c_common_words       : natural := 8;

  -- Samples in memory: bits of I, then of Q. The packed formats have no unused bits between samples. In
  -- each of them full scale is full scale of the stream.
  subtype  t_memory_format is std_logic_vector(1 downto 0);
  constant c_memory_sc16        : t_memory_format := "00";  -- 16+16 bits
  constant c_memory_sc32        : t_memory_format := "01";  -- 32+32 bits
  constant c_memory_sc18        : t_memory_format := "10";  -- 18+18 bits, packed: 4.5 bytes
  constant c_memory_sc24        : t_memory_format := "11";  -- 24+24 bits, packed: 6 bytes

  -- Word 0 has all that is needed to read the rest of the header
  type t_header_start is record
    magic          : std_logic_vector(15 downto 0);
    version        : unsigned(7 downto 0);
    num_hops       : unsigned(7 downto 0);   -- 1 to c_max_hops
    header_words   : unsigned(15 downto 0);  -- length of the whole header
    format_in      : t_memory_format;        -- samples in memory, from software
    format_out     : t_memory_format;        -- samples in memory, to software
    tsi            : unsigned(1 downto 0);   -- time_integer: 0 none, 1 UTC, 2 GPS, 3 other
    tsf            : unsigned(1 downto 0);   -- time_fraction: 0 none, 1 sample count,
                                             -- 2 picoseconds, 3 free running count
    entry_hop      : unsigned(3 downto 0);   -- hop the packet goes to first
    entry_second   : std_logic;              -- ... '1': to its second input
    source_is_beam : std_logic;              -- source_id is '0' an antenna element, '1' a beam
  end record;

  type t_metadata is record
    tag            : std_logic_vector(31 downto 0);  -- for software, passed through
    time_integer   : unsigned(31 downto 0);  -- capture time of the first sample, seconds
    time_fraction  : unsigned(63 downto 0);
    frequency      : signed(63 downto 0);    -- capture frequency in 2**-20 Hz
    sample_rate    : signed(63 downto 0);    -- at the input of the route, in 2**-20 Hz
    num_samples    : unsigned(63 downto 0);  -- at the input of the route, 0: not given
    source_id      : unsigned(15 downto 0);
  end record;

  -- Where an output of a block goes
  type t_destination is record
    used           : std_logic;              -- '0': the output is not connected
    second_input   : std_logic;
    hop            : unsigned(3 downto 0);   -- position in the list of hops, always a later one
  end record;

  type t_hop is record
    block_id       : unsigned(7 downto 0);   -- number of the block
    first_output   : t_destination;
    second_output  : t_destination;
    settings_start : unsigned(15 downto 0);  -- word of the header with the first setting
    settings_words : unsigned(15 downto 0);  -- 0: none
  end record;

  -- Gain control. A block that has it puts this word first in its settings.
  type t_gain is record
    in_shift       : signed(7 downto 0);     -- right shift before the block, negative: left
    in_shift_2     : signed(7 downto 0);     -- the same for the second input
    out_shift      : signed(7 downto 0);     -- right shift after the output gain
    out_gain       : signed(17 downto 0);    -- 65536 is a gain of 1
  end record;

  -- Bits of a sample in memory, in units of 4
  function f_memory_size(memory_format : t_memory_format) return natural;

  function f_header_start(word : t_word) return t_header_start;
  function f_metadata(words : t_word_array(0 to c_common_words-1)) return t_metadata;
  function f_hop(word : t_word) return t_hop;
  function f_gain(word : t_word) return t_gain;

  -- True for a header this version of the hardware can process
  function f_header_ok(start : t_header_start) return boolean;

  -- True if the settings of the hop are inside the header, behind the list of hops
  function f_settings_ok(start : t_header_start; hop : t_hop) return boolean;

end package;

package body pkg_dsp_coproc_1_0 is

  function f_memory_size(memory_format : t_memory_format) return natural is
  begin
    case memory_format is
      when c_memory_sc32 => return 16;
      when c_memory_sc18 => return 9;
      when c_memory_sc24 => return 12;
      when others        => return 8;
    end case;
  end function;

  function f_header_start(word : t_word) return t_header_start is
    variable start : t_header_start;
  begin
    start.magic          := word(15 downto 0);
    start.version        := unsigned(word(23 downto 16));
    start.num_hops       := unsigned(word(31 downto 24));
    start.header_words   := unsigned(word(47 downto 32));
    start.format_in      := word(49 downto 48);
    start.format_out     := word(55 downto 54);
    start.tsi            := unsigned(word(51 downto 50));
    start.tsf            := unsigned(word(53 downto 52));
    start.entry_hop      := unsigned(word(59 downto 56));
    start.entry_second   := word(60);
    start.source_is_beam := word(61);
    return start;
  end function;

  function f_metadata(words : t_word_array(0 to c_common_words-1)) return t_metadata is
    variable metadata : t_metadata;
  begin
    metadata.tag           := words(1)(31 downto 0);
    metadata.time_integer  := unsigned(words(1)(63 downto 32));
    metadata.time_fraction := unsigned(words(2));
    metadata.frequency     := signed(words(3));
    metadata.sample_rate   := signed(words(4));
    metadata.num_samples   := unsigned(words(5));
    metadata.source_id     := unsigned(words(6)(15 downto 0));
    return metadata;
  end function;

  function f_destination(bits : std_logic_vector(5 downto 0)) return t_destination is
  begin
    return (used => bits(5), second_input => bits(4), hop => unsigned(bits(3 downto 0)));
  end function;

  function f_hop(word : t_word) return t_hop is
    variable hop : t_hop;
  begin
    hop.block_id       := unsigned(word(7 downto 0));
    hop.first_output   := f_destination(word(13 downto 8));
    hop.second_output  := f_destination(word(21 downto 16));
    hop.settings_start := unsigned(word(47 downto 32));
    hop.settings_words := unsigned(word(63 downto 48));
    return hop;
  end function;

  function f_gain(word : t_word) return t_gain is
    variable gain : t_gain;
  begin
    gain.in_shift   := signed(word(7 downto 0));
    gain.in_shift_2 := signed(word(15 downto 8));
    gain.out_shift  := signed(word(23 downto 16));
    gain.out_gain   := signed(word(49 downto 32));
    return gain;
  end function;

  function f_header_ok(start : t_header_start) return boolean is
  begin
    return start.magic = c_header_magic
      and start.version = c_header_version
      and start.num_hops >= 1 and start.num_hops <= c_max_hops
      and start.header_words >= c_common_words + resize(start.num_hops, 16)
      and start.entry_hop < start.num_hops;
  end function;

  function f_settings_ok(start : t_header_start; hop : t_hop) return boolean is
  begin
    return hop.settings_words = 0
      or (hop.settings_start >= c_common_words + resize(start.num_hops, 16)
          and resize(hop.settings_start, 17) + hop.settings_words <= start.header_words);
  end function;

end package body;
