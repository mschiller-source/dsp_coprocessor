--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_pack_1_0
-- Description: Makes 128-bit beats for memory from a stream, the reverse of axi_sgdma_unpack, and
--              groups them into bursts of up to 16. It rounds the 32-bit values to those of the format
--              in memory, to even, and saturates them. Words that are not samples (TUSER(0), headers and
--              detections) keep their 64 bits.
--              One word per clock.
--
-- i_flush makes it put out what it holds, although the burst is not full. The answer is always one burst
-- with "flush", in its place among the others. When there is nothing to put out it is "empty" as well: no
-- burst, only the answer. Memory is written in units of 32 bits, so less than 16 bytes stay here when the last
-- sample ends inside of one, which only 18+18 and 24+24 bits do.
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

entity axi_sgdma_pack_1_0 is
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;  -- synchronous, active high

    -- While high no beats come out. The rest of a packet that has started is thrown away, and with
    -- i_discard whole packets are too; without it a new packet waits.
    i_stop         : in  std_logic;
    i_discard      : in  std_logic;
    o_between      : out std_logic;  -- i_stop can end now: no packet is left half
    o_empty        : out std_logic;  -- no packet has started, and nothing is on its way through
    o_holding      : out std_logic;  -- there is data that is not in a burst yet

    i_flush        : in  std_logic;  -- one clock, and not again before the answer

    i_stream       : in  t_stream;
    o_stream_ready : out std_logic;

    i_room         : in  std_logic;  -- for at least 16 more beats, and 8 more bursts
    o_beat         : out t_beat;
    o_beat_valid   : out std_logic;
    o_burst        : out std_logic_vector(c_burst_info_width-1 downto 0);
    o_burst_valid  : out std_logic   -- with the last beat of each burst, or later if it has "flush"
  );
end entity;

architecture rtl of axi_sgdma_pack_1_0 is

  signal ready          : std_logic;
  signal in_packet      : std_logic := '0';
  signal gap            : std_logic := '0';  -- one clock behind each packet: its end can need two beats
  signal memory_format  : t_memory_format := c_memory_sc16;

  -- The word that came in. Nothing is done with it in the first clock, because it comes from far away.
  signal taken          : t_stream := c_stream_idle;
  signal taken_format   : t_memory_format;
  signal taken_no_start : std_logic;  -- a packet that does not start with a header

  -- The same, and whether its values must be rounded up, or would have to be but are the largest one already
  signal word           : t_stream := c_stream_idle;
  signal word_wide      : std_logic;  -- 64 bits in memory
  signal word_no_start  : std_logic;
  signal round_up       : std_logic_vector(0 to 1);
  signal too_large      : std_logic_vector(0 to 1);

  -- As it goes to memory. Sizes and positions count units of 4 bits, because 18+18 bits are 9 of them.
  signal packed         : t_word;     -- 0 above its size
  signal packed_size    : unsigned(4 downto 0);
  signal packed_last    : std_logic;
  signal packed_valid   : std_logic := '0';
  signal packed_sat     : std_logic;
  signal packed_error   : std_logic;
  signal position       : unsigned(4 downto 0) := (others => '0');  -- in the beat

  -- Moved up by less than 32 bits. Then it starts in one of the four 32-bit units of the beat.
  signal moved          : std_logic_vector(95 downto 0);
  signal moved_unit     : unsigned(1 downto 0);
  signal moved_end      : unsigned(5 downto 0);  -- position behind it
  signal moved_last     : std_logic;
  signal moved_valid    : std_logic := '0';
  signal moved_sat      : std_logic;
  signal moved_error    : std_logic;

  signal partial        : t_beat := (others => '0');
  signal rest           : std_logic := '0';  -- partial is the last beat of a packet
  signal rest_unit      : unsigned(1 downto 0);
  signal beat_number    : unsigned(3 downto 0) := (others => '0');  -- in the burst
  signal first_burst    : std_logic := '1';
  signal saturated      : std_logic := '0';
  signal error          : std_logic := '0';
  signal flush          : std_logic := '0';  -- not answered yet

  -- Whether the bits of value above the lowest dropped ones must be rounded up: to the nearest, and to the
  -- even one when it is in the middle
  function f_round_up(value : std_logic_vector(31 downto 0); dropped : natural) return std_logic is
  begin
    return value(dropped-1) and (value(dropped) or (or value(dropped-2 downto 0)));
  end function;

  -- The largest value that these bits can have. It has a 1 in its lowest bit, so all that is dropped decides
  -- by its highest bit.
  function f_too_large(value : std_logic_vector(31 downto 0); dropped : natural) return std_logic is
  begin
    return not value(31) and (and value(30 downto dropped-1));
  end function;

begin

  ready          <= not gap and i_room when i_stop = '0' else not gap and (in_packet or i_discard);
  o_stream_ready <= ready;
  o_between      <= not in_packet and not (i_stream.valid and ready);
  o_empty        <= not (in_packet or taken.valid or word.valid or packed_valid or moved_valid or rest or o_beat_valid);
  o_holding      <= '1' when (taken.valid or word.valid or packed_valid or moved_valid or rest or o_beat_valid) = '1'
                    or position /= 0 or beat_number /= 0 else '0';

  process (i_clk)
    variable new_format   : t_memory_format;
    variable value        : std_logic_vector(31 downto 0);
    variable v_large      : std_logic;
    variable sum          : unsigned(23 downto 0);
    variable v_sat        : std_logic;
    variable v_error      : std_logic;
    variable shifted      : std_logic_vector(95 downto 0);
    variable beats        : std_logic_vector(255 downto 0);
    variable word_end     : unsigned(5 downto 0);
    variable last_unit    : unsigned(1 downto 0);
    variable beat_done    : std_logic;
    variable last_beat    : std_logic;
    variable burst_done   : std_logic;
    variable burst_beats  : unsigned(3 downto 0);  -- number of beats - 1
    variable burst_empty  : std_logic;

    -- One value in the upper bits of 24, rounded to the bits of the format. The others are 0.
    procedure p_round(value : in std_logic_vector(31 downto 0); up : in std_logic; bits : in positive) is
    begin
      sum(23 downto 24 - bits) := unsigned(value(31 downto 32 - bits)) + ("" & up);
    end procedure;
  begin
    if rising_edge(i_clk) then
      --------------------------------------------------------------------------
      -- Take a word
      --------------------------------------------------------------------------
      taken          <= i_stream;
      taken.valid    <= i_stream.valid and ready and not i_stop;
      taken_format   <= memory_format;
      taken_no_start <= not in_packet and not i_stream.user(c_tuser_header);
      gap            <= '0';
      if i_stream.valid = '1' and ready = '1' then
        in_packet <= not i_stream.last;
        gap       <= i_stream.last;
        if in_packet = '0' then
          memory_format <= f_header_start(i_stream.data).format_out;
        end if;
      end if;

      --------------------------------------------------------------------------
      -- Look at it
      --------------------------------------------------------------------------
      word          <= taken;
      word.valid    <= taken.valid and not i_stop;
      word_no_start <= taken_no_start;
      word_wide     <= taken.user(c_tuser_header);
      for k in 0 to 1 loop
        value := taken.data(32*k + 31 downto 32*k);
        case taken_format is
          when c_memory_sc18 => v_large := f_too_large(value, 14); round_up(k) <= f_round_up(value, 14) and not v_large;
          when c_memory_sc24 => v_large := f_too_large(value, 8);  round_up(k) <= f_round_up(value, 8) and not v_large;
          when others        => v_large := f_too_large(value, 16); round_up(k) <= f_round_up(value, 16) and not v_large;
        end case;
        too_large(k) <= v_large;
      end loop;

      --------------------------------------------------------------------------
      -- Convert it. memory_format still belongs to it, because of the gap between packets.
      --------------------------------------------------------------------------
      v_sat       := '0';
      packed      <= word.data;
      packed_size <= to_unsigned(16, 5);
      if word_wide = '0' and memory_format /= c_memory_sc32 then
        packed      <= (others => '0');
        packed_size <= to_unsigned(f_memory_size(memory_format), 5);
        v_sat       := or too_large;
        for k in 0 to 1 loop
          sum := (others => '0');
          case memory_format is
            when c_memory_sc18 =>
              p_round(word.data(32*k + 31 downto 32*k), round_up(k), 18);
              packed(18*k + 17 downto 18*k) <= std_logic_vector(sum(23 downto 6));
            when c_memory_sc24 =>
              p_round(word.data(32*k + 31 downto 32*k), round_up(k), 24);
              packed(24*k + 23 downto 24*k) <= std_logic_vector(sum);
            when others =>
              p_round(word.data(32*k + 31 downto 32*k), round_up(k), 16);
              packed(16*k + 15 downto 16*k) <= std_logic_vector(sum(23 downto 8));
          end case;
        end loop;
      end if;
      packed_last  <= word.last;
      packed_sat   <= v_sat or (word.last and word.user(c_tuser_saturated));
      packed_error <= word_no_start or (word.last and word.user(c_tuser_error));
      packed_valid <= word.valid and not i_stop;

      --------------------------------------------------------------------------
      -- Move it to its place
      --------------------------------------------------------------------------
      shifted := (others => '0');
      for k in 0 to 7 loop
        if position(2 downto 0) = k then
          shifted(4*k + 63 downto 4*k) := packed;
        end if;
      end loop;
      word_end    := resize(position, 6) + packed_size;
      moved       <= shifted;
      moved_unit  <= position(4 downto 3);
      moved_end   <= word_end;
      moved_last  <= packed_last;
      moved_sat   <= packed_sat;
      moved_error <= packed_error;
      moved_valid <= packed_valid and not i_stop;
      if packed_valid = '1' then
        position <= (others => '0') when packed_last = '1' else word_end(4 downto 0);
      end if;

      --------------------------------------------------------------------------
      -- Put it into a beat. What is not used in the last beat of a packet is 0.
      --------------------------------------------------------------------------
      o_beat_valid  <= '0';
      o_burst_valid <= '0';
      beats       := (others => '0');
      beats(127 downto 0) := partial;
      beat_done   := '0';
      last_beat   := '0';
      last_unit   := "11";
      burst_done  := '0';
      burst_beats := beat_number;
      burst_empty := '0';
      v_sat     := saturated;
      v_error   := error;
      if rest = '1' then
        beat_done := '1';
        last_beat := '1';
        last_unit := rest_unit;
        rest      <= '0';
      elsif moved_valid = '1' then
        for k in 0 to 3 loop
          if moved_unit = k then
            beats(32*k + 95 downto 32*k) := beats(32*k + 95 downto 32*k) or moved;
          end if;
        end loop;
        v_sat   := saturated or moved_sat;
        v_error := error or moved_error;
        if moved_end >= 32 then
          beat_done := '1';
        end if;
        if moved_last = '1' then
          if moved_end > 32 then
            rest      <= '1';  -- in the clock of the gap
          else
            beat_done := '1';
            last_beat := '1';
            last_unit := resize(shift_right(moved_end - 1, 3), 2);
          end if;
          rest_unit <= resize(shift_right(moved_end - 33, 3), 2);
        end if;
      elsif flush = '1' and packed_valid = '0' then
        -- position belongs to partial now. When words come so fast that this never happens, a burst fills up
        -- soon, and is the answer.
        burst_done := '1';
        if position(4 downto 3) /= 0 and position(2 downto 0) = 0 then
          beat_done   := '1';
          last_unit   := position(4 downto 3) - 1;
          position    <= (others => '0');
        elsif beat_number /= 0 then
          burst_beats := beat_number - 1;  -- they are out already
        else
          burst_empty := '1';
        end if;
      end if;

      o_beat    <= beats(127 downto 0);
      saturated <= v_sat;
      error     <= v_error;
      if beat_done = '1' then
        partial      <= beats(255 downto 128);
        o_beat_valid <= '1';
        beat_number  <= beat_number + 1;
        if beat_number = c_burst_beats - 1 or last_beat = '1' then
          burst_done := '1';
        end if;
        if last_beat = '1' then
          saturated <= '0';
          error     <= '0';
        end if;
      else
        partial <= beats(127 downto 0);
      end if;
      o_burst_valid <= burst_done;
      if burst_done = '1' then
        beat_number <= (others => '0');
        flush       <= '0';
        if burst_empty = '0' then
          first_burst <= last_beat;
        end if;
      end if;
      if i_flush = '1' then
        flush <= '1';
      end if;
      o_burst <= f_to_slv(t_burst_info'(last_beat => burst_beats,
                                        last_unit => last_unit,
                                        last      => last_beat,
                                        start     => first_burst,
                                        saturated => v_sat and last_beat,
                                        error     => v_error and last_beat,
                                        flush     => flush,
                                        empty     => burst_empty));

      if i_stop = '1' or i_reset = '1' then
        o_beat_valid  <= '0';
        o_burst_valid <= '0';
        position      <= (others => '0');
        partial       <= (others => '0');
        rest          <= '0';
        beat_number   <= (others => '0');
        first_burst   <= '1';
        saturated     <= '0';
        error         <= '0';
        flush         <= '0';
      end if;
      if i_reset = '1' then
        in_packet    <= '0';
        gap          <= '0';
        taken.valid  <= '0';
        word.valid   <= '0';
        packed_valid <= '0';
        moved_valid  <= '0';
      end if;
    end if;
  end process;

end architecture;
