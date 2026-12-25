--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axis_crossbar_1_0
-- Description: Connects any input stream to any output stream, all at full rate at the same time.
--              A connection is made with i_connect and ends by itself after the TLAST beat.
--              An input can also be connected to nowhere (i_connect_drop): its beats are thrown away
--              up to and including TLAST. Inputs that are not connected are stalled.
--              Connect only ports that are not busy, and each output to one input.
--
-- Inputs and outputs can be far from each other. So each beat has a register at its input and one behind the
-- multiplexer of its output, and neither waits for anything: what is on its way always finds a place in the FIFO
-- at the output. An input is ready only while there is room for that.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;

entity axis_crossbar_1_0 is
  generic (
    g_num_inputs   : positive := 4;
    g_num_outputs  : positive := 4
  );
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;  -- synchronous, active high

    i_streams      : in  t_stream_array(0 to g_num_inputs-1);
    o_ready        : out std_logic_vector(0 to g_num_inputs-1);
    o_streams      : out t_stream_array(0 to g_num_outputs-1);
    i_ready        : in  std_logic_vector(0 to g_num_outputs-1);

    i_connect      : in  std_logic;
    i_connect_drop : in  std_logic;  -- with i_connect: the input goes nowhere
    i_input        : in  natural range 0 to g_num_inputs-1;
    i_output       : in  natural range 0 to g_num_outputs-1;

    o_input_busy   : out std_logic_vector(0 to g_num_inputs-1);  -- until its TLAST has passed
    o_output_busy  : out std_logic_vector(0 to g_num_outputs-1)
  );
end entity;

architecture rtl of axis_crossbar_1_0 is

  type t_input_select  is array (0 to g_num_outputs-1) of natural range 0 to g_num_inputs-1;
  type t_output_select is array (0 to g_num_inputs-1)  of natural range 0 to g_num_outputs-1;

  -- Both directions of each connection, so that data and ready each need one multiplexer only
  signal input_of       : t_input_select  := (others => 0);
  signal output_of      : t_output_select := (others => 0);
  signal input_busy     : std_logic_vector(0 to g_num_inputs-1)  := (others => '0');
  signal output_busy    : std_logic_vector(0 to g_num_outputs-1) := (others => '0');
  signal drop           : std_logic_vector(0 to g_num_inputs-1)  := (others => '0');

  -- A new connection, one clock later, with a bit for each port
  signal connect_input  : std_logic_vector(0 to g_num_inputs-1)  := (others => '0');
  signal connect_output : std_logic_vector(0 to g_num_outputs-1) := (others => '0');
  signal connect_drop   : std_logic;
  signal connect_from   : natural range 0 to g_num_inputs-1;
  signal connect_to     : natural range 0 to g_num_outputs-1;

  -- A beat is data, user and last
  constant c_beat_width : positive := c_word_width + c_tuser_width + 1;
  type t_beats is array (natural range <>) of std_logic_vector(c_beat_width-1 downto 0);
  signal input_ready    : std_logic_vector(0 to g_num_inputs-1)  := (others => '0');
  signal from_input     : t_beats(0 to g_num_inputs-1);
  signal from_valid     : std_logic_vector(0 to g_num_inputs-1)  := (others => '0');
  signal to_output      : t_beats(0 to g_num_outputs-1);
  signal to_valid       : std_logic_vector(0 to g_num_outputs-1) := (others => '0');

  -- What the multiplexers of an output work with: input_of one clock later, with a copy for each part of a beat.
  -- A single register would have to reach all of them in one clock. The first beat of a connection comes later still.
  constant c_num_parts  : positive := 4;
  constant c_part_width : positive := (c_beat_width + c_num_parts - 1) / c_num_parts;
  type t_part_select is array (0 to g_num_outputs-1, 0 to c_num_parts-1) of natural range 0 to g_num_inputs-1;
  signal selected       : t_part_select := (others => (others => 0));
  attribute keep        : string;
  attribute keep of selected : signal is "true";  -- or the copies become one register again
  signal output_open    : std_logic_vector(0 to g_num_outputs-1) := (others => '0');  -- selected is valid

  -- After the count gets to the limit up to 4 more beats come: one for the register with has_room, one for
  -- input_ready, and the ones in from_input and to_output
  constant c_fifo_log2  : positive := 4;
  constant c_limit      : positive := 2**c_fifo_log2 - 4;
  signal has_room       : std_logic_vector(0 to g_num_outputs-1) := (others => '0');
  signal not_full       : std_logic_vector(0 to g_num_outputs-1);

begin

  o_input_busy  <= input_busy;
  o_output_busy <= output_busy;
  o_ready       <= input_ready;

  process (i_clk)
    variable from : natural range 0 to g_num_inputs-1;
  begin
    if rising_edge(i_clk) then
      for k in 0 to g_num_inputs-1 loop
        from_input(k)  <= i_streams(k).last & i_streams(k).user & i_streams(k).data;
        from_valid(k)  <= i_streams(k).valid and input_ready(k);
        input_ready(k) <= input_busy(k) and (drop(k) or has_room(output_of(k)));
        if i_streams(k).valid = '1' and i_streams(k).last = '1' and input_ready(k) = '1' then
          input_busy(k)  <= '0';
          input_ready(k) <= '0';  -- the next beat is one of the next packet
        end if;
      end loop;

      for k in 0 to g_num_outputs-1 loop
        for part in 0 to c_num_parts-1 loop
          selected(k, part) <= input_of(k);
        end loop;
        output_open(k) <= output_busy(k);

        for b in 0 to c_beat_width-1 loop
          to_output(k)(b) <= from_input(selected(k, b / c_part_width))(b);
        end loop;
        from        := selected(k, c_num_parts-1);  -- the copy for the part with last
        to_valid(k) <= from_valid(from) and output_open(k);
        if from_valid(from) = '1' and output_open(k) = '1' and from_input(from)(c_beat_width-1) = '1' then
          output_busy(k) <= '0';
          output_open(k) <= '0';
        end if;
      end loop;

      connect_drop <= i_connect_drop;
      connect_from <= i_input;
      connect_to   <= i_output;
      for k in 0 to g_num_inputs-1 loop
        connect_input(k) <= i_connect when i_input = k else '0';
        if connect_input(k) = '1' then
          assert input_busy(k) = '0'
            report "crossbar input " & integer'image(k) & " is already connected" severity failure;
          input_busy(k) <= '1';
          drop(k)       <= connect_drop;
          output_of(k)  <= connect_to;
        end if;
      end loop;
      for k in 0 to g_num_outputs-1 loop
        connect_output(k) <= i_connect and not i_connect_drop when i_output = k else '0';
        if connect_output(k) = '1' then
          assert output_busy(k) = '0'
            report "crossbar output " & integer'image(k) & " is already connected" severity failure;
          output_busy(k) <= '1';
          input_of(k)    <= connect_from;
        end if;
      end loop;

      if i_reset = '1' then
        input_busy     <= (others => '0');
        output_busy    <= (others => '0');
        input_ready    <= (others => '0');
        connect_input  <= (others => '0');
        connect_output <= (others => '0');
        output_open    <= (others => '0');
        from_valid     <= (others => '0');
        to_valid       <= (others => '0');
      end if;
    end if;
  end process;

  gen_outputs : for k in 0 to g_num_outputs-1 generate
    signal fifo_out : std_logic_vector(c_beat_width-1 downto 0);
    signal count    : unsigned(c_fifo_log2 downto 0);
  begin
    fifo : entity dsp_coproc.fifo_sync_1_0
      generic map (g_width => c_beat_width, g_depth_log2 => c_fifo_log2, g_ram_style => "distributed")
      port map (
        i_clk   => i_clk,
        i_reset => i_reset,
        i_data  => to_output(k),
        i_valid => to_valid(k),
        o_ready => not_full(k),
        o_data  => fifo_out,
        o_valid => o_streams(k).valid,
        i_ready => i_ready(k),
        o_count => count
      );
    o_streams(k).data <= fifo_out(c_word_width-1 downto 0);
    o_streams(k).user <= fifo_out(c_word_width+c_tuser_width-1 downto c_word_width);
    o_streams(k).last <= fifo_out(c_beat_width-1);

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        has_room(k) <= '1' when count < c_limit else '0';
        assert to_valid(k) = '0' or not_full(k) = '1' or i_reset = '1'
          report "no room for a beat" severity failure;
      end if;
    end process;
  end generate;

end architecture;
