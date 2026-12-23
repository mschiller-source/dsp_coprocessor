--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_pack_1_0
-- Description: Makes 128-bit beats for memory from a stream, the reverse of axi_sgdma_unpack, and
--              groups them into bursts of up to 16. For packets with 16+16 bit samples in memory it
--              rounds the 32-bit values to even and saturates them.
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

    i_stream       : in  t_stream;
    o_stream_ready : out std_logic;

    i_room         : in  std_logic;  -- for at least 16 more beats, and 8 more bursts
    o_beat         : out t_beat;
    o_beat_valid   : out std_logic;
    o_burst        : out std_logic_vector(c_burst_info_width-1 downto 0);
    o_burst_valid  : out std_logic   -- with the last beat of each burst
  );
end entity;

architecture rtl of axi_sgdma_pack_1_0 is

  signal ready         : std_logic;
  signal in_packet     : std_logic := '0';
  signal sc32          : std_logic := '0';

  -- The word that came in, and whether its 16-bit values must be rounded up
  signal word          : t_stream := c_stream_idle;
  signal word_wide     : std_logic;  -- 64 bits in memory
  signal word_no_start : std_logic;  -- a packet that does not start with a header
  signal round_up      : std_logic_vector(0 to 1);

  -- As it goes to memory
  signal packed         : t_word;
  signal packed_wide    : std_logic;
  signal packed_last    : std_logic;
  signal packed_valid   : std_logic := '0';
  signal packed_sat     : std_logic;
  signal packed_error   : std_logic;

  signal position      : unsigned(1 downto 0) := "00";
  signal partial       : t_beat;
  signal beat_number   : unsigned(3 downto 0) := (others => '0');  -- in the burst
  signal first_burst   : std_logic := '1';
  signal saturated     : std_logic := '0';
  signal error         : std_logic := '0';

  function f_round_up(value : std_logic_vector(31 downto 0)) return std_logic is
  begin
    -- To the nearest, and to the even one when it is in the middle
    return value(15) and (value(16) or (or value(14 downto 0)));
  end function;

begin

  ready          <= i_room when i_stop = '0' else in_packet or i_discard;
  o_stream_ready <= ready;
  o_between      <= not in_packet and not (i_stream.valid and ready);
  o_empty        <= '1' when in_packet = '0' and word.valid = '0' and packed_valid = '0' and position = 0
                    and o_beat_valid = '0' else '0';

  process (i_clk)
    variable header       : std_logic;
    variable rounded      : unsigned(15 downto 0);
    variable beat         : t_beat;
    variable v_sat        : std_logic;
    variable v_error      : std_logic;
    variable last_unit    : unsigned(1 downto 0);
    variable beat_done    : boolean;
  begin
    if rising_edge(i_clk) then
      --------------------------------------------------------------------------
      -- Take a word
      --------------------------------------------------------------------------
      header := i_stream.user(c_tuser_header);
      word   <= i_stream;
      word.valid    <= i_stream.valid and ready and not i_stop;
      word_wide     <= header or (sc32 and in_packet);
      word_no_start <= not in_packet and not header;
      round_up      <= f_round_up(i_stream.data(31 downto 0)) & f_round_up(i_stream.data(63 downto 32));
      if i_stream.valid = '1' and ready = '1' then
        in_packet <= not i_stream.last;
        if in_packet = '0' then
          sc32 <= f_header_start(i_stream.data).memory_sc32;
        end if;
      end if;

      --------------------------------------------------------------------------
      -- Convert it
      --------------------------------------------------------------------------
      v_sat := '0';
      packed <= word.data;
      if word_wide = '0' then
        packed <= (others => '0');
        for k in 0 to 1 loop
          rounded := unsigned(word.data(32*k + 31 downto 32*k + 16));
          if round_up(k) = '1' then
            if rounded = x"7FFF" then
              v_sat   := '1';
            else
              rounded := rounded + 1;
            end if;
          end if;
          packed(16*k + 15 downto 16*k) <= std_logic_vector(rounded);
        end loop;
      end if;
      packed_wide  <= word_wide;
      packed_last  <= word.last;
      packed_sat   <= v_sat or (word.last and word.user(c_tuser_saturated));
      packed_error <= word_no_start or (word.last and word.user(c_tuser_error));
      packed_valid <= word.valid and not i_stop;

      --------------------------------------------------------------------------
      -- Put it into a beat. What is not used in the last beat of a packet is 0.
      --------------------------------------------------------------------------
      o_beat_valid  <= '0';
      o_burst_valid <= '0';
      if packed_valid = '1' then
        beat := partial;
        if position = 0 then
          beat := (others => '0');
        end if;
        beat(32*to_integer(position) + 31 downto 32*to_integer(position)) := packed(31 downto 0);
        last_unit := position;
        if packed_wide = '1' then
          -- Position is 0 or 2: header words come first, and 32+32 bit samples are never mixed with others
          if position(1) = '1' then
            beat(127 downto 96) := packed(63 downto 32);
          else
            beat(63 downto 32)  := packed(63 downto 32);
          end if;
          last_unit := position(1) & '1';
        end if;
        beat_done := last_unit = 3 or packed_last = '1';
        partial   <= beat;
        o_beat    <= beat;
        position  <= last_unit + 1;
        v_sat     := saturated or packed_sat;
        v_error   := error or packed_error;
        saturated <= v_sat;
        error     <= v_error;

        if beat_done then
          o_beat_valid <= '1';
          position     <= "00";
          beat_number  <= beat_number + 1;
          if beat_number = c_burst_beats - 1 or packed_last = '1' then
            o_burst_valid <= '1';
            beat_number   <= (others => '0');
            first_burst   <= packed_last;
          end if;
          if packed_last = '1' then
            saturated <= '0';
            error     <= '0';
          end if;
        end if;
        o_burst <= f_to_slv(t_burst_info'(last_beat => beat_number,
                                          last_unit => last_unit,
                                          last      => packed_last,
                                          start     => first_burst,
                                          saturated => v_sat and packed_last,
                                          error     => v_error and packed_last));
      end if;

      if i_stop = '1' or i_reset = '1' then
        o_beat_valid  <= '0';
        o_burst_valid <= '0';
        position      <= "00";
        beat_number   <= (others => '0');
        first_burst   <= '1';
        saturated     <= '0';
        error         <= '0';
      end if;
      if i_reset = '1' then
        in_packet   <= '0';
        word.valid  <= '0';
        packed_valid <= '0';
      end if;
    end if;
  end process;

end architecture;
