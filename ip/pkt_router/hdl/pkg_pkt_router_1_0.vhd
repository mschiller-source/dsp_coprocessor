--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_pkt_router_1_0
-- Description: Definitions for the packet router: which router ports each block is connected to,
--              and what the route controller and the header readers tell each other.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;

package pkg_pkt_router_1_0 is

  -- The connections of one block. The inputs are numbers in o_to_blocks of the router, the outputs
  -- are numbers in i_from_blocks. A DMA channel to software is a block with one input and no output.
  constant c_no_port : integer := -1;
  type t_block_ports is record
    in_1  : integer;
    in_2  : integer;
    out_1 : integer;
    out_2 : integer;
  end record;
  -- The index is the number of the block in the packet header, counted from 0
  type t_block_ports_array is array (natural range <>) of t_block_ports;
  -- For a number that no block has
  constant c_no_block : t_block_ports := (c_no_port, c_no_port, c_no_port, c_no_port);

  -- How many router ports the blocks need, at least 1 so that there is always an array
  function f_num_to_blocks(blocks : t_block_ports_array) return positive;
  function f_num_from_blocks(blocks : t_block_ports_array) return positive;

  -- True if the ports are numbered without gaps and no two blocks share one
  function f_blocks_ok(blocks : t_block_ports_array) return boolean;

  -- Why a packet was dropped
  subtype  t_drop_reason is std_logic_vector(2 downto 0);
  type     t_drop_reason_array is array (natural range <>) of t_drop_reason;
  constant c_drop_none          : t_drop_reason := "000";
  constant c_drop_header        : t_drop_reason := "001";  -- not a header this version understands
  constant c_drop_short         : t_drop_reason := "010";  -- ended inside the header
  constant c_drop_unknown_block : t_drop_reason := "011";  -- there is no block with this number
  constant c_drop_route         : t_drop_reason := "100";  -- the route is not possible
  constant c_drop_cancelled     : t_drop_reason := "101";  -- software stopped the channel

  -- What a header reader shows the route controller while its packet waits to start
  type t_route_request is record
    waiting      : std_logic;
    tag          : std_logic_vector(31 downto 0);
    num_hops     : unsigned(4 downto 0);
    entry_hop    : unsigned(3 downto 0);
    entry_second : std_logic;
    hop_word     : t_word;  -- of the hop the controller asked for, one clock later
  end record;
  type t_route_request_array is array (natural range <>) of t_route_request;

end package;

package body pkg_pkt_router_1_0 is

  function f_num_to_blocks(blocks : t_block_ports_array) return positive is
    variable highest : integer := 0;
  begin
    for b in blocks'range loop
      highest := maximum(highest, maximum(blocks(b).in_1, blocks(b).in_2));
    end loop;
    return highest + 1;
  end function;

  function f_num_from_blocks(blocks : t_block_ports_array) return positive is
    variable highest : integer := 0;
  begin
    for b in blocks'range loop
      highest := maximum(highest, maximum(blocks(b).out_1, blocks(b).out_2));
    end loop;
    return highest + 1;
  end function;

  function f_blocks_ok(blocks : t_block_ports_array) return boolean is
    variable inputs      : integer_vector(0 to f_num_to_blocks(blocks)-1)   := (others => 0);
    variable outputs     : integer_vector(0 to f_num_from_blocks(blocks)-1) := (others => 0);
    variable any_output  : boolean := false;
  begin
    for b in blocks'range loop
      if blocks(b).in_1 >= 0 then
        inputs(blocks(b).in_1) := inputs(blocks(b).in_1) + 1;
      end if;
      if blocks(b).in_2 >= 0 then
        inputs(blocks(b).in_2) := inputs(blocks(b).in_2) + 1;
      end if;
      if blocks(b).out_1 >= 0 then
        outputs(blocks(b).out_1) := outputs(blocks(b).out_1) + 1;
        any_output := true;
      end if;
      if blocks(b).out_2 >= 0 then
        outputs(blocks(b).out_2) := outputs(blocks(b).out_2) + 1;
        any_output := true;
      end if;
    end loop;
    for k in inputs'range loop
      if inputs(k) /= 1 then
        return false;
      end if;
    end loop;
    for k in outputs'range loop
      if outputs(k) /= 1 and any_output then
        return false;
      end if;
    end loop;
    return true;
  end function;

end package body;
