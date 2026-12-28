--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_settings_1_0
-- Description: Reads the settings of one block from the packets that go by.
--
-- Listens to a stream and does not change it. Looks for g_block_id in the list of hops in the header,
-- follows the pointer there, and keeps the g_settings_words words it finds.
--
-- Each word that is taken from the stream is on o_word one clock later, and all other outputs belong to that one.
-- o_valid is high with the first sample of a packet if the header was good and had the settings of
-- this block, in the number of words it expects. If it is low there, the block must not process the
-- packet. It goes low after TLAST, so that a packet without a header is not valid either.
-- o_settings stays as it is until the settings of the next packet arrive.
--
-- o_taken(k) is high while word k of the settings is on o_word, for a block that writes into it.
-- It is never high for a word of another block: not for a bad header, and not if the number of words is wrong.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;

entity pkt_settings_1_0 is
  generic (
    g_block_id       : natural range 0 to 255 := 0;
    g_settings_words : positive := 1
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;  -- synchronous, active high

    -- The stream to listen to
    s_axis_tdata  : in  std_logic_vector(c_word_width-1 downto 0);
    s_axis_tuser  : in  std_logic_vector(c_tuser_width-1 downto 0);
    s_axis_tlast  : in  std_logic;
    s_axis_tvalid : in  std_logic;
    s_axis_tready : in  std_logic;

    -- The word that has been taken in the clock before
    o_word        : out std_logic_vector(c_word_width-1 downto 0);
    o_word_user   : out std_logic_vector(c_tuser_width-1 downto 0);
    o_word_last   : out std_logic;
    o_word_valid  : out std_logic;

    -- Word 0 of the settings in the lowest bits
    o_settings    : out std_logic_vector(g_settings_words*c_word_width-1 downto 0);
    o_valid       : out std_logic;
    o_taken       : out std_logic_vector(0 to g_settings_words-1)  -- together with o_word
  );
end entity;

architecture rtl of pkt_settings_1_0 is

  -- What is worked out from a word of the header is in registers when the next word comes: where the list of
  -- hops ends, the highest place that the settings can start at, and how far away they are.
  type t_part is (s_start, s_common, s_hops, s_settings);
  signal word         : std_logic_vector(c_word_width-1 downto 0);
  signal word_user    : std_logic_vector(c_tuser_width-1 downto 0);
  signal word_last    : std_logic;
  signal word_valid   : std_logic := '0';
  -- What the word says if it is a hop, found out on its way into the register. What it is compared with comes from the
  -- first word of the header, long before.
  signal hop_is_mine  : std_logic;
  signal hop_is_good  : std_logic;                                 -- the same as f_settings_ok for this number of words
  signal part         : t_part := s_start;                         -- of the header, that the next word belongs to
  signal position     : unsigned(4 downto 0);                      -- of that word, up to the end of the list of hops
  signal last_hop     : unsigned(4 downto 0);                      -- its position
  signal last_start   : signed(17 downto 0);                       -- where the settings can start at the latest
  -- The parts of f_header_ok, and one clock later all of it. The first setting comes much later.
  signal check        : std_logic := '0';
  signal version_ok   : std_logic;
  signal hops_ok      : std_logic;
  signal length_ok    : std_logic;
  signal header_ok    : std_logic := '0';
  signal found        : std_logic := '0';                          -- the hop of this block
  signal distance     : signed(16 downto 0);                       -- words before the settings, -1 when they are there
  -- One bit for each word of the settings, high for the one that comes next, and the last bit when all are there. Not a
  -- number: with many settings it would have to be compared for each of them, and get to all their registers, in one clock.
  signal next_word    : std_logic_vector(0 to g_settings_words) := (0 => '1', others => '0');
  signal header_word  : std_logic;
  signal is_setting   : std_logic;                                 -- the word on the bus is one of this block
  signal settings     : t_word_array(0 to g_settings_words-1) := (others => (others => '0'));

begin

  gen_settings : for i in settings'range generate
    o_settings((i+1)*c_word_width-1 downto i*c_word_width) <= settings(i);
  end generate;
  o_valid <= header_ok and next_word(g_settings_words);

  o_word       <= word;
  o_word_user  <= word_user;
  o_word_last  <= word_last;
  o_word_valid <= word_valid;

  process (i_clk)
    variable hop : t_hop;
  begin
    if rising_edge(i_clk) then
      word        <= s_axis_tdata;
      word_user   <= s_axis_tuser;
      word_last   <= s_axis_tlast;
      word_valid  <= s_axis_tvalid and s_axis_tready and not i_reset;
      hop         := f_hop(s_axis_tdata);
      hop_is_mine <= '1' when hop.block_id = g_block_id else '0';
      hop_is_good <= '1' when hop.settings_words = g_settings_words and hop.settings_start > last_hop
                     and signed(resize(hop.settings_start, last_start'length)) <= last_start else '0';
    end if;
  end process;

  header_word <= word_valid and word_user(c_tuser_header);
  is_setting  <= header_word and found and distance(distance'high);
  gen_taken : for i in o_taken'range generate
    o_taken(i) <= is_setting and header_ok and next_word(i);
  end generate;

  process (i_clk)
    variable start : t_header_start;
    variable hop   : t_hop;
  begin
    if rising_edge(i_clk) then
      check <= '0';
      if check = '1' then
        header_ok <= version_ok and hops_ok and length_ok;
      end if;

      if header_word = '1' then
        position <= position + 1;

        case part is
          when s_start =>
            start      := f_header_start(word);
            version_ok <= '1' when start.magic = c_header_magic and start.version = c_header_version else '0';
            hops_ok    <= '1' when start.num_hops >= 1 and start.num_hops <= c_max_hops
                          and start.entry_hop < start.num_hops else '0';
            length_ok  <= '1' when start.header_words >= c_common_words + resize(start.num_hops, 16) else '0';
            check      <= '1';
            position   <= to_unsigned(1, position'length);
            -- A good header has at most 16 hops
            last_hop   <= to_unsigned(c_common_words - 1, last_hop'length) + start.num_hops(4 downto 0);
            last_start <= signed(resize(start.header_words, last_start'length)) - g_settings_words;
            part       <= s_common;

          when s_common =>
            if position = c_common_words - 1 then
              part <= s_hops;
            end if;

          when s_hops =>
            hop := f_hop(word);
            if hop_is_mine = '1' then
              found    <= '1';
              distance <= signed(resize(hop.settings_start, distance'length)) - signed(resize(position, distance'length)) - 2;
              if found = '1' or hop_is_good = '0' then
                header_ok <= '0';
              end if;
            end if;
            if position = last_hop then
              part <= s_settings;
            end if;

          when s_settings =>
            null;
        end case;

        if found = '1' and distance(distance'high) = '0' then
          distance <= distance - 1;
        end if;
        if is_setting = '1' and next_word(g_settings_words) = '0' then
          next_word <= '0' & next_word(0 to g_settings_words-1);
        end if;
        for i in settings'range loop
          if is_setting = '1' and next_word(i) = '1' then
            settings(i) <= word;
          end if;
        end loop;
      end if;

      if (word_valid = '1' and word_last = '1') or i_reset = '1' then
        part      <= s_start;
        check     <= '0';
        header_ok <= '0';
        found     <= '0';
        next_word <= (0 => '1', others => '0');
      end if;
    end if;
  end process;

end architecture;
