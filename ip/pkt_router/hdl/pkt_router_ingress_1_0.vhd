--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_router_ingress_1_0
-- Description: Holds a packet from software until the route controller starts it. Keeps the common
--              header words and the list of hops, shows them to the controller, and when the packet
--              starts sends them on, followed by the rest of the packet. A packet the controller
--              rejects, or with a header that cannot be used, is thrown away up to its TLAST.
--              A packet that ends inside the settings can no longer be stopped: it goes on with
--              the error bit set on its last beat.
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

entity pkt_router_ingress_1_0 is
  port (
    i_clk           : in  std_logic;
    i_reset         : in  std_logic;  -- synchronous, active high

    i_packet        : in  t_stream;
    o_packet_ready  : out std_logic;
    o_stream        : out t_stream;
    i_stream_ready  : in  std_logic;

    o_request       : out t_route_request;
    i_hop           : in  unsigned(3 downto 0);  -- which hop word the controller wants to see
    i_start         : in  std_logic;
    i_reject        : in  std_logic;
    i_reject_reason : in  t_drop_reason;

    o_drop          : out std_logic;             -- one clock for each packet thrown away
    o_drop_reason   : out t_drop_reason := c_drop_none
  );
end entity;

architecture rtl of pkt_router_ingress_1_0 is

  type t_state is (s_store, s_short, s_wait, s_replay, s_pass, s_drop);
  signal state     : t_state := s_store;

  signal words     : t_word_array(0 to 31);  -- the first c_common_words + c_max_hops are used
  attribute ram_style : string;
  attribute ram_style of words : signal is "distributed";
  signal address   : unsigned(4 downto 0);
  signal read_word : t_word;                 -- words(address), one clock later

  signal count     : unsigned(4 downto 0) := (others => '0');  -- words stored, or sent again
  signal last_word : unsigned(4 downto 0);                     -- position of the last hop
  signal start     : t_header_start;
  signal tag       : std_logic_vector(31 downto 0);
  -- Word 0 is checked when it comes out of the memory again, in two steps: the parts of f_header_ok, then all of it.
  -- That is done 4 clocks after it came in, and long before the end of the list of hops in a good header.
  signal checking   : std_logic_vector(1 to 3) := (others => '0');  -- word 0 is in the memory, in read_word, in parts
  signal version_ok : std_logic;
  signal hops_ok    : std_logic;
  signal length_ok  : std_logic;
  signal is_good    : std_logic;
  signal is_bad     : std_logic := '0';
  signal advance   : std_logic;
  signal waiting   : std_logic := '0';       -- state = s_wait, in a register of its own for the controller
  signal replay_valid : std_logic := '0';
  signal replay_done  : std_logic := '0';  -- the word in read_word is the last one

begin

  ------------------------------------------------------------------------------
  -- Stored words: written while they come in, then read by the controller, then sent on
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if state = s_store and i_packet.valid = '1' then
        words(to_integer(count)) <= i_packet.data;
      end if;
      if advance = '1' then
        read_word <= words(to_integer(address));
      end if;
    end if;
  end process;

  with state select address <=
    to_unsigned(c_common_words, 5) + i_hop when s_wait,
    count                                  when s_replay,
    (others => '0')                        when others;
  advance <= '1' when state = s_wait or replay_valid = '0' or i_stream_ready = '1' else '0';

  o_request <= (waiting      => waiting,
                tag          => tag,
                num_hops     => start.num_hops(4 downto 0),
                entry_hop    => start.entry_hop,
                entry_second => start.entry_second,
                hop_word     => read_word);

  ------------------------------------------------------------------------------
  -- Streams
  ------------------------------------------------------------------------------
  with state select o_packet_ready <=
    '1'            when s_store | s_drop,
    i_stream_ready when s_pass,
    '0'            when others;

  process (all)
  begin
    if state = s_pass then
      o_stream <= i_packet;
      if i_packet.last = '1' and i_packet.user(c_tuser_header) = '1' then
        o_stream.user(c_tuser_error) <= '1';
      end if;
    else
      o_stream       <= c_stream_idle;
      o_stream.data  <= read_word;
      o_stream.user(c_tuser_header) <= '1';
      o_stream.valid <= replay_valid;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Control
  ------------------------------------------------------------------------------
  process (i_clk)
    variable header : t_header_start;
  begin
    if rising_edge(i_clk) then
      o_drop     <= '0';
      checking   <= '0' & checking(1 to 2);
      header     := f_header_start(read_word);
      version_ok <= '1' when header.magic = c_header_magic and header.version = c_header_version else '0';
      hops_ok    <= '1' when header.num_hops >= 1 and header.num_hops <= c_max_hops
                    and header.entry_hop < header.num_hops else '0';
      length_ok  <= '1' when header.header_words >= c_common_words + resize(header.num_hops, 16) else '0';
      if checking(3) = '1' then
        is_good <= version_ok and hops_ok and length_ok;
        is_bad  <= not (version_ok and hops_ok and length_ok);
      end if;

      case state is
        when s_store =>
          if i_packet.valid = '1' then
            count <= count + 1;
            if count = 0 then
              start       <= f_header_start(i_packet.data);
              last_word   <= to_unsigned(c_common_words - 1, 5) + unsigned(i_packet.data(28 downto 24));  -- num_hops
              checking(1) <= '1';
              is_good     <= '0';
            elsif count = 1 then
              tag <= i_packet.data(31 downto 0);
            end if;
          end if;

          if i_packet.valid = '1' and i_packet.last = '1' then
            -- Not even one word behind the list of hops
            state         <= s_short;
          elsif is_bad = '1' then
            o_drop        <= '1';
            o_drop_reason <= c_drop_header;
            state         <= s_drop;
          elsif i_packet.valid = '1' and is_good = '1' and count = last_word then
            waiting       <= '1';
            state         <= s_wait;
          end if;

        when s_short =>
          count <= (others => '0');
          if is_good = '1' or is_bad = '1' then
            o_drop        <= '1';
            o_drop_reason <= c_drop_header when is_bad = '1' else c_drop_short;
            is_bad        <= '0';
            state         <= s_store;
          end if;

        when s_wait =>
          count        <= (others => '0');
          replay_valid <= '0';
          replay_done  <= '0';
          if i_start = '1' then
            waiting       <= '0';
            state         <= s_replay;
          elsif i_reject = '1' then
            waiting       <= '0';
            o_drop        <= '1';
            o_drop_reason <= i_reject_reason;
            state         <= s_drop;
          end if;

        when s_replay =>
          if advance = '1' then
            if replay_done = '1' then
              replay_valid <= '0';
              state        <= s_pass;
            else
              replay_valid <= '1';
              count        <= count + 1;
              if count = last_word then
                replay_done <= '1';
              end if;
            end if;
          end if;

        when s_pass =>
          count <= (others => '0');
          if i_packet.valid = '1' and i_packet.last = '1' and i_stream_ready = '1' then
            state <= s_store;
          end if;

        when s_drop =>
          count  <= (others => '0');
          is_bad <= '0';
          if i_packet.valid = '1' and i_packet.last = '1' then
            state <= s_store;
          end if;
      end case;

      if i_reset = '1' then
        state        <= s_store;
        count        <= (others => '0');
        checking     <= (others => '0');
        waiting      <= '0';
        is_bad       <= '0';
        replay_valid <= '0';
        o_drop       <= '0';
      end if;
    end if;
  end process;

end architecture;
