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
  signal position       : unsigned(5 downto 0) := to_unsigned(c_beat_start, 6);  -- of the next word
  signal size_format    : t_memory_format := c_memory_sc32;                      -- has the size of the next word
  signal size           : unsigned(4 downto 0);

  signal in_packet      : std_logic := '0';
  signal in_header      : std_logic := '1';     -- the next word is a header word
  signal header_left    : unsigned(15 downto 0);  -- header words after this one
  signal memory_format  : t_memory_format := c_memory_sc16;

  signal used_end       : unsigned(5 downto 0);  -- where the used part of the beat ends
  signal word_end       : unsigned(5 downto 0);
  signal beat_done      : std_logic;
  signal cut            : std_logic;             -- the packet ends in the middle of a word

  -- First stage: the 32-bit unit in which the word starts, and what follows it
  signal advance_1      : std_logic;
  signal valid_1        : std_logic := '0';
  signal part           : std_logic_vector(75 downto 0);
  signal fine           : unsigned(2 downto 0);  -- where the word starts in it
  signal wide           : std_logic;             -- 64 bits, fine is 0
  signal part_format    : t_memory_format;
  signal header_1       : std_logic;
  signal error_1        : std_logic;
  signal last_1         : std_logic;

  -- Second stage: the word
  signal advance_2      : std_logic;
  signal valid_2        : std_logic := '0';

  -- The beat is done when a word starts behind this position. It could be worked out from the ends of the word and of
  -- the beat, but that takes two adders in a row.
  -- The last beat ends the packet if less than 32 bits are left behind the word: they only fill it up to a multiple of
  -- 32 bits. Another beat ends when the word after this one is not completely in it.
  type t_limits is array (0 to 31) of signed(6 downto 0);  -- for the format, i_last and i_last_unit
  function f_limits return t_limits is
    variable result     : t_limits;
    variable size       : natural;
  begin
    for k in 0 to 3 loop
      size := f_memory_size(std_logic_vector(to_unsigned(k, 2)));
      for unit in 0 to 3 loop
        result(8*k + unit)     := to_signed(c_beat_end - 2*size, 7);
        result(8*k + 4 + unit) := to_signed(2*c_beat_start + 8*unit - 8 - size, 7);
      end loop;
    end loop;
    return result;
  end function;
  constant c_limits     : t_limits := f_limits;
  signal limit          : signed(6 downto 0);

begin

  advance_2      <= not valid_2 or i_stream_ready;
  advance_1      <= not valid_1 or advance_2;
  o_stream.valid <= valid_2;
  o_idle         <= not in_packet and not valid_1 and not valid_2;

  size      <= to_unsigned(f_memory_size(size_format), 5);
  used_end  <= ('0' & i_last_unit & "000") + to_unsigned(2*c_beat_start, 6);
  word_end  <= position + size;
  cut       <= '1' when word_end > used_end else '0';
  limit     <= c_limits(to_integer(unsigned(size_format) & i_last & i_last_unit));
  beat_done <= '1' when signed('0' & position) > limit else '0';
  o_ready   <= advance_1 and beat_done;

  process (i_clk)
    variable window     : std_logic_vector(6*32 + 11 downto 0);
    variable start      : t_header_start;
    variable new_header : std_logic;
    variable new_format : t_memory_format;
    variable word       : t_word;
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
          if position(5 downto 3) = k then
            part <= window(32*k + 75 downto 32*k);
          end if;
        end loop;
        fine        <= position(2 downto 0);
        wide        <= in_header;
        if memory_format = c_memory_sc32 then
          wide      <= '1';
        end if;
        part_format <= memory_format;
        header_1    <= in_header;
        error_1     <= cut;
        last_1      <= i_last and beat_done;

        if i_valid = '1' then
          new_header  := in_header;
          new_format  := memory_format;
          in_packet   <= '1';
          header_left <= header_left - 1;
          if in_packet = '0' then
            -- A packet starts with a beat
            start       := f_header_start(i_beat(63 downto 0));
            new_format  := start.format_in;
            header_left <= start.header_words - 2;
            new_header  := '1' when start.header_words > 1 else '0';
          elsif header_left = 0 then
            new_header  := '0';
          end if;

          position <= word_end;
          if beat_done = '1' then
            position <= word_end - 32;
            before   <= i_beat(127 downto 96);
            if i_last = '1' then
              position   <= to_unsigned(c_beat_start, 6);
              in_packet  <= '0';
              new_header := '1';
            end if;
          end if;
          in_header     <= new_header;
          memory_format <= new_format;
          size_format   <= c_memory_sc32 when new_header = '1' else new_format;  -- header words have 64 bits too

        elsif i_abort = '1' then
          valid_1   <= in_packet;
          part      <= (others => '0');
          header_1  <= in_header;
          error_1   <= '1';
          last_1    <= '1';
          position  <= to_unsigned(c_beat_start, 6);
          size_format <= c_memory_sc32;
          in_packet <= '0';
          in_header <= '1';
        end if;
      end if;

      --------------------------------------------------------------------------
      -- Second stage
      --------------------------------------------------------------------------
      if advance_2 = '1' then
        valid_2 <= valid_1;
        word    := part(63 downto 0);
        for k in 1 to 7 loop
          if fine = k then
            word(47 downto 0) := part(4*k + 47 downto 4*k);
          end if;
        end loop;
        if wide = '1' then
          o_stream.data <= part(63 downto 0);
        else
          o_stream.data <= (others => '0');
          case part_format is
            when c_memory_sc18 =>
              o_stream.data(31 downto 14) <= word(17 downto 0);
              o_stream.data(63 downto 46) <= word(35 downto 18);
            when c_memory_sc24 =>
              o_stream.data(31 downto  8) <= word(23 downto 0);
              o_stream.data(63 downto 40) <= word(47 downto 24);
            when others =>
              o_stream.data(31 downto 16) <= word(15 downto 0);
              o_stream.data(63 downto 48) <= word(31 downto 16);
          end case;
        end if;
        o_stream.user                 <= (others => '0');
        o_stream.user(c_tuser_header) <= header_1;
        o_stream.user(c_tuser_error)  <= error_1;
        o_stream.last                 <= last_1;
      end if;

      if i_reset = '1' then
        position  <= to_unsigned(c_beat_start, 6);
        size_format <= c_memory_sc32;
        in_packet <= '0';
        in_header <= '1';
        valid_1   <= '0';
        valid_2   <= '0';
      end if;
    end if;
  end process;

end architecture;
