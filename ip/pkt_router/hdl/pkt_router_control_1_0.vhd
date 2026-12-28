--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_router_control_1_0
-- Description: Decides which waiting packet starts, and connects its route in the crossbar.
--
-- Packets are looked at in turn. For each one the list of hops is read and checked; then
--   * a route that is not possible is rejected,
--   * a route with a block that is still in use is tried again later,
--   * otherwise all its connections are made and the packet starts.
-- A packet gets all its blocks at once or none, so two packets can never block each other by each
-- holding a block the other one needs.
--
-- A route with exactly one input that nothing goes to needs a second packet from software: one with
-- the same tag and the same list of hops, which enters at that input. Both start together.
--
-- The first packet that has to wait for a block claims all the blocks it needs: nothing else can
-- start on them until it did. So it cannot be overtaken forever by packets that need fewer blocks.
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

entity pkt_router_control_1_0 is
  generic (
    g_num_packets      : positive;            -- header readers, crossbar inputs 0 and up
    g_blocks           : t_block_ports_array  -- their outputs are the crossbar inputs after those
  );
  port (
    i_clk              : in  std_logic;
    i_reset            : in  std_logic;  -- synchronous, active high

    i_requests         : in  t_route_request_array(0 to g_num_packets-1);
    i_cancel           : in  std_logic_vector(0 to g_num_packets-1);  -- reject what waits here
    o_hop              : out unsigned(3 downto 0);
    o_start            : out std_logic_vector(0 to g_num_packets-1);
    o_reject           : out std_logic_vector(0 to g_num_packets-1);
    o_reject_reason    : out t_drop_reason;

    -- See axis_crossbar
    o_connect          : out std_logic;
    o_connect_drop     : out std_logic;
    o_input            : out natural range 0 to g_num_packets+f_num_from_blocks(g_blocks)-1;
    o_output           : out natural range 0 to f_num_to_blocks(g_blocks)-1;
    i_input_busy       : in  std_logic_vector(0 to g_num_packets+f_num_from_blocks(g_blocks)-1);
    i_output_busy      : in  std_logic_vector(0 to f_num_to_blocks(g_blocks)-1)
  );
end entity;

architecture rtl of pkt_router_control_1_0 is

  constant c_num_from_blocks : positive := f_num_from_blocks(g_blocks);
  constant c_num_to_blocks   : positive := f_num_to_blocks(g_blocks);
  constant c_num_blocks      : positive := g_blocks'length;

  ------------------------------------------------------------------------------
  -- The block table in a form for hardware. Index 0 is the first input or output, 1 the second.
  ------------------------------------------------------------------------------
  type t_in_port is record
    exists : std_logic;
    number : natural range 0 to c_num_to_blocks-1;
  end record;
  type t_out_port is record
    exists : std_logic;
    number : natural range 0 to g_num_packets+c_num_from_blocks-1;  -- behind those of the packets, as in o_input
  end record;
  type t_in_ports  is array (natural range <>) of t_in_port;
  type t_out_ports is array (natural range <>) of t_out_port;

  type t_block is record
    exists : std_logic;
    number : natural range 0 to c_num_blocks-1;
    inp    : t_in_ports(0 to 1);
    outp   : t_out_ports(0 to 1);
  end record;
  type t_block_rom is array (0 to 255) of t_block;

  function f_in_port(number : integer) return t_in_port is
  begin
    if number >= 0 then
      return ('1', number);
    end if;
    return ('0', 0);
  end function;

  function f_out_port(number : integer) return t_out_port is
  begin
    if number >= 0 then
      return ('1', g_num_packets + number);
    end if;
    return ('0', 0);
  end function;

  function f_block_rom return t_block_rom is
    variable exists : std_logic;
    variable rom : t_block_rom := (others => ('0', 0, (others => ('0', 0)), (others => ('0', 0))));
  begin
    for b in 0 to c_num_blocks-1 loop
      exists := '0';
      if maximum(g_blocks(g_blocks'low + b).in_1, g_blocks(g_blocks'low + b).in_2) >= 0 then
        exists := '1';
      end if;
      rom(b) := (exists => exists,
                 number => b,
                 inp    => (f_in_port(g_blocks(g_blocks'low + b).in_1),
                            f_in_port(g_blocks(g_blocks'low + b).in_2)),
                 outp   => (f_out_port(g_blocks(g_blocks'low + b).out_1),
                            f_out_port(g_blocks(g_blocks'low + b).out_2)));
    end loop;
    return rom;
  end function;
  constant c_block_rom : t_block_rom := f_block_rom;

  ------------------------------------------------------------------------------
  type t_state is (s_select, s_address, s_read, s_look_up, s_check, s_partner, s_decide,
                   s_entry, s_entry_partner, s_connect, s_start, s_settle);
  signal state          : t_state := s_select;
  signal settle_count   : unsigned(1 downto 0);

  signal current        : natural range 0 to g_num_packets-1 := 0;
  signal request        : t_route_request;
  signal cancel         : std_logic_vector(0 to g_num_packets-1) := (others => '0');  -- i_cancel, one clock later
  signal hop            : unsigned(3 downto 0);
  signal last_hop       : std_logic;
  signal hop_fields     : t_hop;
  signal hop_block      : t_block;
  signal block_busy     : std_logic_vector(0 to c_num_blocks-1);

  -- What the walk over the hops has found. Inputs of hops are numbered hop * 2, + 1 for the second.
  signal fed            : std_logic_vector(31 downto 0);  -- something goes to this input
  signal used           : std_logic_vector(0 to c_num_blocks-1);
  signal unknown_block  : std_logic;
  signal impossible     : std_logic;
  signal reasons        : std_logic_vector(0 to 7) := (others => '0');  -- why it is, found in the clock before
  -- What fed says about this hop, and about the ones that it sends to. Looked up a clock before it is needed.
  signal fed_here       : std_logic_vector(0 to 1);
  signal fed_there      : std_logic_vector(0 to 1);
  signal bad_there      : std_logic_vector(0 to 1);       -- no hop that comes later
  signal same_there     : std_logic;                      -- both outputs to the same input
  signal blocked        : std_logic;
  signal missing        : std_logic;                      -- an input nothing goes to
  signal missing_input  : unsigned(4 downto 0);
  signal different      : std_logic_vector(0 to g_num_packets-1);  -- list of hops is not the same
  -- Compared with those of the current packet, a part of the hop word at a time, one clock later
  type t_differences is array (0 to g_num_packets-1) of std_logic_vector(0 to 3);
  signal hop_differs    : t_differences;
  signal same_tag       : std_logic_vector(0 to g_num_packets-1);
  signal has_partner    : std_logic;
  signal partner        : natural range 0 to g_num_packets-1;

  -- Kept from that walk to make the connections. in_ports is by input number, the rest by output:
  -- hop * 2, + 1 for the second.
  signal in_ports       : t_in_ports(0 to 31);
  signal out_ports      : t_out_ports(0 to 31);
  signal goes_nowhere   : std_logic_vector(0 to 31);
  type t_input_numbers is array (0 to 31) of unsigned(4 downto 0);
  signal goes_to        : t_input_numbers;
  signal connect_index  : unsigned(4 downto 0);
  -- The next connection: to this input of a hop. One clock later its port has been looked up.
  signal link_valid     : std_logic := '0';
  signal link_drop      : std_logic;
  signal link_from      : natural range 0 to g_num_packets+c_num_from_blocks-1;
  signal link_to        : unsigned(4 downto 0);

  signal claimed        : std_logic := '0';
  signal claim_owner    : natural range 0 to g_num_packets-1;
  signal claim_blocks   : std_logic_vector(0 to c_num_blocks-1);
  signal claim_overlaps : std_logic;                      -- used has some of them, a clock later: known in s_decide

  function f_next(number : natural) return natural is
  begin
    if number = g_num_packets-1 then
      return 0;
    end if;
    return number + 1;
  end function;

begin

  assert f_blocks_ok(g_blocks)
    report "the router ports in g_blocks have gaps or are used twice" severity failure;

  o_hop <= hop;

  process (i_clk)
    variable busy : std_logic;
  begin
    if rising_edge(i_clk) then
      cancel <= i_cancel;
      for k in 0 to g_num_packets-1 loop
        for part in 0 to 3 loop
          -- One that was not yet waiting did not show its hop words from the start
          hop_differs(k)(part) <= '1' when i_requests(k).waiting = '0'
            or i_requests(k).hop_word(16*part+15 downto 16*part) /= request.hop_word(16*part+15 downto 16*part) else '0';
        end loop;
        same_tag(k) <= '1' when i_requests(k).tag = request.tag and i_requests(k).num_hops = request.num_hops else '0';
      end loop;
      for b in 0 to c_num_blocks-1 loop
        busy := '0';
        for k in 0 to 1 loop
          if c_block_rom(b).inp(k).exists = '1' then
            busy := busy or i_output_busy(c_block_rom(b).inp(k).number);
          end if;
          if c_block_rom(b).outp(k).exists = '1' then
            busy := busy or i_input_busy(c_block_rom(b).outp(k).number);
          end if;
        end loop;
        block_busy(b) <= busy;
      end loop;
    end if;
  end process;

  process (i_clk)
    variable input       : unsigned(4 downto 0);
    variable v_fed       : std_logic_vector(31 downto 0);
    variable v_missing   : std_logic;
    variable v_blocked   : std_logic;
    variable v_reject    : boolean;
    variable destination : t_destination;
  begin
    if rising_edge(i_clk) then
      o_start    <= (others => '0');
      o_reject   <= (others => '0');
      link_valid <= '0';
      v_reject   := false;
      reasons    <= (others => '0');
      if or reasons then
        impossible <= '1';
      end if;

      claim_overlaps <= or (claim_blocks and used);

      o_connect      <= link_valid;
      o_connect_drop <= link_drop;
      o_input        <= link_from;
      o_output       <= in_ports(to_integer(link_to)).number;

      case state is

        when s_select =>
          hop           <= (others => '0');
          fed           <= (others => '0');
          used          <= (others => '0');
          unknown_block <= '0';
          impossible    <= '0';
          blocked       <= i_input_busy(current);  -- the end of the packet before is still in there
          missing       <= '0';
          different     <= (others => '0');
          settle_count  <= (others => '0');
          request       <= i_requests(current);
          if i_requests(current).waiting = '0' then
            current <= f_next(current);
          elsif cancel(current) = '1' then
            v_reject        := true;
            o_reject_reason <= c_drop_cancelled;
          else
            fed(to_integer(i_requests(current).entry_hop & i_requests(current).entry_second)) <= '1';
            state <= s_address;
          end if;

        ------------------------------------------------------------------------
        -- First walk over the hops: is the route possible, and are its blocks free?
        ------------------------------------------------------------------------
        when s_address =>
          state <= s_read;

        when s_read =>
          hop_fields <= f_hop(i_requests(current).hop_word);
          request    <= i_requests(current);
          last_hop   <= '1' when resize(hop, 5) + 1 = i_requests(current).num_hops else '0';
          state      <= s_look_up;

        when s_look_up =>
          hop_block <= c_block_rom(to_integer(hop_fields.block_id));
          for k in 0 to 1 loop
            destination  := hop_fields.first_output when k = 0 else hop_fields.second_output;
            fed_here(k)  <= fed(to_integer(hop & to_unsigned(k, 1)));
            fed_there(k) <= fed(to_integer(destination.hop & destination.second_input));
            bad_there(k) <= '1' when destination.hop <= hop or destination.hop >= request.num_hops else '0';
          end loop;
          same_there <= '1' when hop_fields.first_output.used = '1' and hop_fields.first_output.hop = hop_fields.second_output.hop
                        and hop_fields.first_output.second_input = hop_fields.second_output.second_input else '0';
          state     <= s_check;

        when s_check =>
          for k in 0 to g_num_packets-1 loop
            if or hop_differs(k) then
              different(k) <= '1';
            end if;
          end loop;

          if hop_block.exists = '0' then
            unknown_block <= '1';
          else
            reasons(0) <= used(hop_block.number);
            used(hop_block.number) <= '1';
            if block_busy(hop_block.number) = '1' then
              blocked <= '1';
            end if;
          end if;

          v_fed     := fed;
          v_missing := missing;
          for k in 0 to 1 loop
            input := hop & to_unsigned(k, 1);
            in_ports(to_integer(input)) <= hop_block.inp(k);
            if hop_block.inp(k).exists = '0' then
              reasons(1 + k) <= fed_here(k);
            elsif fed_here(k) = '0' then
              reasons(3 + k) <= v_missing;  -- more than two packets would have to meet
              v_missing     := '1';
              missing_input <= input;
            end if;
          end loop;
          for k in 0 to 1 loop
            destination := hop_fields.first_output when k = 0 else hop_fields.second_output;
            input       := destination.hop & destination.second_input;
            out_ports(to_integer(hop & to_unsigned(k, 1)))    <= hop_block.outp(k);
            goes_nowhere(to_integer(hop & to_unsigned(k, 1))) <= not destination.used;
            goes_to(to_integer(hop & to_unsigned(k, 1)))      <= input;
            if destination.used = '1' then
              reasons(5 + k) <= not hop_block.outp(k).exists or bad_there(k) or fed_there(k);
              if k = 1 then
                reasons(7)   <= same_there;
              end if;
              v_fed(to_integer(input)) := '1';
            end if;
          end loop;
          fed     <= v_fed;
          missing <= v_missing;

          if last_hop = '1' then
            state <= s_partner;
          else
            hop   <= hop + 1;
            state <= s_address;
          end if;

        ------------------------------------------------------------------------
        -- Start, reject, or try again later
        ------------------------------------------------------------------------
        when s_partner =>
          has_partner <= '0';
          for k in 0 to g_num_packets-1 loop
            if k /= current and i_requests(k).waiting = '1' and cancel(k) = '0' and different(k) = '0'
              and same_tag(k) = '1'
              and i_requests(k).entry_hop & i_requests(k).entry_second = missing_input
              and missing = '1' then
              has_partner <= '1';
              partner     <= k;
            end if;
          end loop;
          state <= s_decide;

        when s_decide =>
          v_blocked := blocked;
          if has_partner = '1' and i_input_busy(partner) = '1' then
            v_blocked := '1';
          end if;
          if claimed = '1' and claim_owner /= current and not (has_partner = '1' and claim_owner = partner)
            and claim_overlaps = '1' then
            v_blocked := '1';
          end if;

          if unknown_block = '1' or impossible = '1' then
            v_reject        := true;
            o_reject_reason <= c_drop_unknown_block when unknown_block = '1' else c_drop_route;
          elsif missing = '1' and has_partner = '0' then
            -- Only the other packet can help. Do not keep blocks from others until it is there.
            if claim_owner = current then
              claimed <= '0';
            end if;
            current <= f_next(current);
            state   <= s_select;
          elsif v_blocked = '1' then
            if claimed = '0' then
              claimed      <= '1';
              claim_owner  <= current;
              claim_blocks <= used;
            end if;
            current <= f_next(current);
            state   <= s_select;
          else
            if claim_owner = current or (has_partner = '1' and claim_owner = partner) then
              claimed <= '0';
            end if;
            state <= s_entry;
          end if;

        ------------------------------------------------------------------------
        -- Second walk: connect. No data moves before the packet starts.
        ------------------------------------------------------------------------
        when s_entry =>
          connect_index <= (others => '0');
          link_valid    <= '1';
          link_drop     <= '0';
          link_from     <= current;
          link_to       <= request.entry_hop & request.entry_second;
          state         <= s_entry_partner when has_partner = '1' else s_connect;

        when s_entry_partner =>
          link_valid <= '1';
          link_from  <= partner;
          link_to    <= missing_input;
          state      <= s_connect;

        when s_connect =>
          link_valid    <= out_ports(to_integer(connect_index)).exists;
          link_drop     <= goes_nowhere(to_integer(connect_index));
          link_from     <= out_ports(to_integer(connect_index)).number;
          link_to       <= goes_to(to_integer(connect_index));
          connect_index <= connect_index + 1;
          if connect_index = hop & '1' then  -- hop is still the last one
            state <= s_start;
          end if;

        when s_start =>
          o_start(current) <= '1';
          if has_partner = '1' then
            o_start(partner) <= '1';
          end if;
          state <= s_settle;

        when s_settle =>
          -- Until the header readers no longer wait and block_busy shows the new connections
          settle_count <= settle_count + 1;
          if settle_count = 3 then
            current <= f_next(current);
            state   <= s_select;
          end if;
      end case;

      if v_reject then
        o_reject(current) <= '1';
        if claim_owner = current then
          claimed <= '0';
        end if;
        state <= s_settle;
      end if;

      if i_reset = '1' then
        state      <= s_select;
        current    <= 0;
        claimed    <= '0';
        o_start    <= (others => '0');
        o_reject   <= (others => '0');
        link_valid <= '0';
        o_connect  <= '0';
      end if;
    end if;
  end process;

end architecture;
