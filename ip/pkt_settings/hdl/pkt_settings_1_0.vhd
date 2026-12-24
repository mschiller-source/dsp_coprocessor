--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_settings_1_0
-- Description: Reads the settings of one block from the packets that go by.
--
-- Listens to a stream and does not change or delay it. Looks for g_block_id in the list of hops in
-- the header, follows the pointer there, and keeps the g_settings_words words it finds.
--
-- o_valid is high with the first sample of a packet if the header was good and had the settings of
-- this block, in the number of words it expects. If it is low there, the block must not process the
-- packet. It goes low after TLAST, so that a packet without a header is not valid either.
-- o_settings stays as it is until the settings of the next packet arrive.
--
-- o_taken(k) is high in the clock in which word k of the settings goes by, for a block that writes into it.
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

    -- Word 0 of the settings in the lowest bits
    o_settings    : out std_logic_vector(g_settings_words*c_word_width-1 downto 0);
    o_valid       : out std_logic;
    o_taken       : out std_logic_vector(0 to g_settings_words-1)  -- without a register
  );
end entity;

architecture rtl of pkt_settings_1_0 is

  signal position     : unsigned(15 downto 0) := (others => '0');  -- of the word in the header
  signal start        : t_header_start;
  signal header_ok    : std_logic := '0';
  signal found        : std_logic := '0';                          -- the hop of this block
  signal first_word   : unsigned(15 downto 0);                     -- of its settings
  signal num_captured : natural range 0 to g_settings_words := 0;
  signal is_setting   : std_logic;                                 -- the word on the bus is one of this block
  signal settings     : t_word_array(0 to g_settings_words-1) := (others => (others => '0'));

begin

  gen_settings : for i in settings'range generate
    o_settings((i+1)*c_word_width-1 downto i*c_word_width) <= settings(i);
  end generate;
  o_valid <= '1' when header_ok = '1' and num_captured = g_settings_words else '0';

  is_setting <= '1' when s_axis_tvalid = '1' and s_axis_tready = '1' and s_axis_tuser(c_tuser_header) = '1'
                and found = '1' and position >= first_word and num_captured < g_settings_words else '0';
  gen_taken : for i in o_taken'range generate
    o_taken(i) <= is_setting and header_ok when num_captured = i else '0';
  end generate;

  process (i_clk)
    variable hop : t_hop;
  begin
    if rising_edge(i_clk) then
      if s_axis_tvalid = '1' and s_axis_tready = '1' then

        if s_axis_tuser(c_tuser_header) = '1' then
          position <= position + 1;

          if position = 0 then
            start        <= f_header_start(s_axis_tdata);
            header_ok    <= '1' when f_header_ok(f_header_start(s_axis_tdata)) else '0';
            found        <= '0';
            num_captured <= 0;

          elsif position >= c_common_words and position < c_common_words + resize(start.num_hops, 16) then
            hop := f_hop(s_axis_tdata);
            if hop.block_id = g_block_id then
              found      <= '1';
              first_word <= hop.settings_start;
              if found = '1' or hop.settings_words /= g_settings_words or not f_settings_ok(start, hop) then
                header_ok <= '0';
              end if;
            end if;

          elsif is_setting = '1' then
            settings(num_captured) <= s_axis_tdata;
            num_captured           <= num_captured + 1;
          end if;
        end if;

        if s_axis_tlast = '1' then
          position  <= (others => '0');
          header_ok <= '0';
        end if;
      end if;

      if i_reset = '1' then
        position     <= (others => '0');
        header_ok    <= '0';
        num_captured <= 0;
      end if;
    end if;
  end process;

end architecture;
