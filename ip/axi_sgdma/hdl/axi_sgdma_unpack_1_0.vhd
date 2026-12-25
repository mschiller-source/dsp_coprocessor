--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_unpack_1_0
-- Description: Makes a stream of header words and samples from 128-bit beats of memory. A header word
--              has 64 bits. The header says how long it is, and which format the samples behind it
--              have, see pkg_dsp_coproc. Their values go to the top of the 32 bits in the stream, so a
--              full scale sample is full scale in every format.
--              One word per clock.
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

entity axi_sgdma_unpack_1_0 is
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;  -- synchronous, active high

    i_beat        : in  t_beat;
    i_last_unit   : in  unsigned(1 downto 0);  -- the last 32 bits of the beat that are used
    i_last        : in  std_logic;             -- the packet ends with this beat
    i_valid       : in  std_logic;
    o_ready       : out std_logic;

    -- While high, a packet that has started is ended with the error bit. No beats may come.
    i_abort       : in  std_logic;
    o_idle        : out std_logic;             -- between packets, and nothing waits at the output

    o_stream      : out t_stream;
    i_stream_ready : in  std_logic
  );
end entity;

architecture rtl of axi_sgdma_unpack_1_0 is

  -- A sample can start in one beat and end in the next. At most 32 of its bits are in the first one, so
  -- words are taken from these 160 bits: the last 32 of the beat before, and then the beat.
  -- Positions and sizes count units of 4 bits, because 18+18 bits are 9 of them.
  constant c_beat_start : natural := 8;
  constant c_beat_end   : natural := 40;
  signal before         : std_logic_vector(31 downto 0) := (others => '0');
  constant c_most       : positive := 16;       -- the size of a word with 64 bits

  -- Where the next word is, and what depends on it and on its size. It is all worked out with the word before: whether a
  -- beat is done has to get to all bits of the next one in the same clock.
  type t_place is record
    position    : unsigned(5 downto 0);
    word_end    : unsigned(5 downto 0);
    -- The beat is done with this word: if it is the last beat, when its last used unit of 32 bits comes before this one
    -- (less than 32 bits behind the word only fill the packet up to a multiple of 32 bits). If it is another beat,
    -- when the word after this one, with the same size, is not completely in it.
    unit_after  : unsigned(2 downto 0);
    done        : std_logic;
  end record;
  type t_size is record
    size        : unsigned(4 downto 0);
    less_one    : unsigned(3 downto 0);
  end record;
  function f_size(size : natural) return t_size is
  begin
    return (size => to_unsigned(size, 5), less_one => to_unsigned(size - 1, 4));
  end function;
  function f_place(position : unsigned(5 downto 0); size : t_size) return t_place is
    variable result : t_place;
    variable last   : unsigned(5 downto 0);
  begin
    result.position  := position;
    result.word_end  := position + size.size;
    last             := position + size.less_one;
    result.unit_after := last(5 downto 3);
    result.done      := '1' when resize(position, 7) + (size.size & '0') > c_beat_end else '0';
    return result;
  end function;
  constant c_first_place : t_place := f_place(to_unsigned(c_beat_start, 6), f_size(c_most));
  signal place          : t_place := c_first_place;
  signal next_size      : t_size := f_size(c_most);  -- of the word after that one

  signal in_packet      : std_logic := '0';
  signal in_header      : std_logic := '1';     -- the next word is a header word
  signal header_left    : unsigned(15 downto 0);  -- header words after this one, and 2 more
  signal header_ends    : std_logic;              -- there are none
  signal memory_format  : t_memory_format := c_memory_sc16;

  signal used_end       : unsigned(5 downto 0);  -- where the used part of the beat ends
  signal beat_done      : std_logic;
  signal cut            : std_logic;             -- the packet ends in the middle of a word

  -- First stage: the 32-bit unit in which the word starts, and what follows it
  signal advance_1      : std_logic;
  signal valid_1        : std_logic := '0';
  signal part           : std_logic_vector(75 downto 0);
  -- The format and where the word starts in the unit, in one number: a choice of 16 fits into one level of logic.
  -- 18+18 bits can start at each of the 8 positions, 24+24 bits at two of them, and all others only at the first one.
  constant c_choose_18  : natural := 0;
  constant c_choose_24  : natural := 8;
  constant c_choose_16  : natural := 10;
  constant c_choose_64  : natural := 11;
  signal choice         : unsigned(3 downto 0);
  attribute max_fanout  : integer;
  attribute max_fanout of choice : signal is 100;
  signal header_1       : std_logic;
  signal error_1        : std_logic;
  signal last_1         : std_logic;

  -- Second stage: the word
  signal advance_2      : std_logic;
  signal valid_2        : std_logic := '0';

begin

  advance_2      <= not valid_2 or i_stream_ready;
  advance_1      <= not valid_1 or advance_2;
  o_stream.valid <= valid_2;
  o_idle         <= not in_packet and not valid_1 and not valid_2;

  used_end  <= ('0' & i_last_unit & "000") + to_unsigned(2*c_beat_start, 6);
  cut       <= '1' when place.word_end > used_end else '0';
  beat_done <= '1' when (i_last = '1' and place.unit_after > i_last_unit) or (i_last = '0' and place.done = '1') else '0';
  o_ready   <= advance_1 and beat_done;

  process (i_clk)
    variable window     : std_logic_vector(6*32 + 11 downto 0);
    variable start      : t_header_start;
    variable new_header : std_logic;
    variable new_format : t_memory_format;
    variable words      : t_word_array(0 to 15);  -- for each choice
  begin
    if rising_edge(i_clk) then
      --------------------------------------------------------------------------
      -- First stage
      --------------------------------------------------------------------------
      if advance_1 = '1' then
        valid_1 <= i_valid;
        window  := (others => '0');
        window(159 downto 0) := i_beat & before;
        part        <= (others => '0');
        for k in 0 to 4 loop
          if place.position(5 downto 3) = k then
            part <= window(32*k + 75 downto 32*k);
          end if;
        end loop;
        case memory_format is
          when c_memory_sc18 => choice <= to_unsigned(c_choose_18, 4) or resize(place.position(2 downto 0), 4);
          when c_memory_sc24 => choice <= to_unsigned(c_choose_24, 4) or resize(place.position(2 downto 2), 4);
          when c_memory_sc32 => choice <= to_unsigned(c_choose_64, 4);
          when others        => choice <= to_unsigned(c_choose_16, 4);
        end case;
        if in_header = '1' then
          choice    <= to_unsigned(c_choose_64, 4);
        end if;
        header_1    <= in_header;
        error_1     <= cut;
        last_1      <= i_last and beat_done;

        if i_valid = '1' then
          new_header  := in_header;
          new_format  := memory_format;
          in_packet   <= '1';
          header_left <= header_left - 1;
          header_ends <= '1' when header_left = 3 else '0';
          -- Header words have 64 bits too
          next_size   <= f_size(c_most);
          if in_packet = '1' and (in_header = '0' or header_ends = '1' or header_left = 3) then
            next_size <= f_size(f_memory_size(memory_format));
          end if;
          if in_packet = '0' then
            -- A packet starts with a beat. The next two words belong to the header too, whatever the first one says: the
            -- router refuses a header with less than 5 words. So their places do not depend on the beat.
            start       := f_header_start(i_beat(63 downto 0));
            new_format  := start.format_in;
            header_left <= start.header_words;
            header_ends <= '0';
            new_header  := '1';
          elsif header_ends = '1' then
            new_header  := '0';
          end if;

          place <= f_place(place.word_end, next_size);
          if beat_done = '1' then
            place  <= f_place(place.word_end - 32, next_size);
            before <= i_beat(127 downto 96);
            if i_last = '1' then
              place      <= c_first_place;
              next_size  <= f_size(c_most);
              in_packet  <= '0';
              new_header := '1';
            end if;
          end if;
          in_header     <= new_header;
          memory_format <= new_format;

        elsif i_abort = '1' then
          valid_1   <= in_packet;
          part      <= (others => '0');
          header_1  <= in_header;
          error_1   <= '1';
          last_1    <= '1';
          place     <= c_first_place;
          next_size <= f_size(c_most);
          in_packet <= '0';
          in_header <= '1';
        end if;
      end if;

      --------------------------------------------------------------------------
      -- Second stage
      --------------------------------------------------------------------------
      if advance_2 = '1' then
        valid_2 <= valid_1;
        words   := (others => (others => '0'));
        for k in 0 to 7 loop
          words(c_choose_18 + k)(31 downto 14) := part(4*k + 17 downto 4*k);
          words(c_choose_18 + k)(63 downto 46) := part(4*k + 35 downto 4*k + 18);
        end loop;
        for k in 0 to 1 loop
          words(c_choose_24 + k)(31 downto  8) := part(16*k + 23 downto 16*k);
          words(c_choose_24 + k)(63 downto 40) := part(16*k + 47 downto 16*k + 24);
        end loop;
        words(c_choose_16)(31 downto 16) := part(15 downto 0);
        words(c_choose_16)(63 downto 48) := part(31 downto 16);
        words(c_choose_64)               := part(63 downto 0);
        o_stream.data                 <= words(to_integer(choice));
        o_stream.user                 <= (others => '0');
        o_stream.user(c_tuser_header) <= header_1;
        o_stream.user(c_tuser_error)  <= error_1;
        o_stream.last                 <= last_1;
      end if;

      if i_reset = '1' then
        place     <= c_first_place;
        next_size <= f_size(c_most);
        in_packet <= '0';
        in_header <= '1';
        valid_1   <= '0';
        valid_2   <= '0';
      end if;
    end if;
  end process;

end architecture;
