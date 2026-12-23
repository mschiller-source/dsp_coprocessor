--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axis_crossbar_1_0
-- Description: Connects any input stream to any output stream, all at full rate at the same time.
--              A connection is made with i_connect and ends by itself after the TLAST beat.
--              An input can also be connected to nowhere (i_connect_drop): its beats are thrown away
--              up to and including TLAST. Inputs that are not connected are stalled.
--              Connect only ports that are not busy, and each output to one input.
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
  signal input_of     : t_input_select  := (others => 0);
  signal output_of    : t_output_select := (others => 0);
  signal input_busy   : std_logic_vector(0 to g_num_inputs-1)  := (others => '0');
  signal output_busy  : std_logic_vector(0 to g_num_outputs-1) := (others => '0');
  signal drop         : std_logic_vector(0 to g_num_inputs-1)  := (others => '0');

  signal from_input   : t_stream_array(0 to g_num_inputs-1);
  signal input_ready  : std_logic_vector(0 to g_num_inputs-1);
  signal to_output    : t_stream_array(0 to g_num_outputs-1);
  signal output_ready : std_logic_vector(0 to g_num_outputs-1);

begin

  o_input_busy  <= input_busy;
  o_output_busy <= output_busy;

  gen_inputs : for k in 0 to g_num_inputs-1 generate
    skidbuffer : entity dsp_coproc.axis_skidbuffer_1_0
      generic map (g_data_width => c_word_width, g_user_width => c_tuser_width)
      port map (
        i_clk         => i_clk,
        i_reset       => i_reset,
        s_axis_tdata  => i_streams(k).data,
        s_axis_tuser  => i_streams(k).user,
        s_axis_tlast  => i_streams(k).last,
        s_axis_tvalid => i_streams(k).valid,
        s_axis_tready => o_ready(k),
        m_axis_tdata  => from_input(k).data,
        m_axis_tuser  => from_input(k).user,
        m_axis_tlast  => from_input(k).last,
        m_axis_tvalid => from_input(k).valid,
        m_axis_tready => input_ready(k)
      );
    input_ready(k) <= input_busy(k) and (drop(k) or output_ready(output_of(k)));
  end generate;

  gen_outputs : for k in 0 to g_num_outputs-1 generate
    to_output(k).data  <= from_input(input_of(k)).data;
    to_output(k).user  <= from_input(input_of(k)).user;
    to_output(k).last  <= from_input(input_of(k)).last;
    to_output(k).valid <= from_input(input_of(k)).valid and output_busy(k);
    skidbuffer : entity dsp_coproc.axis_skidbuffer_1_0
      generic map (g_data_width => c_word_width, g_user_width => c_tuser_width)
      port map (
        i_clk         => i_clk,
        i_reset       => i_reset,
        s_axis_tdata  => to_output(k).data,
        s_axis_tuser  => to_output(k).user,
        s_axis_tlast  => to_output(k).last,
        s_axis_tvalid => to_output(k).valid,
        s_axis_tready => output_ready(k),
        m_axis_tdata  => o_streams(k).data,
        m_axis_tuser  => o_streams(k).user,
        m_axis_tlast  => o_streams(k).last,
        m_axis_tvalid => o_streams(k).valid,
        m_axis_tready => i_ready(k)
      );
  end generate;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      for k in 0 to g_num_inputs-1 loop
        if from_input(k).valid = '1' and from_input(k).last = '1' and input_ready(k) = '1' then
          input_busy(k) <= '0';
        end if;
      end loop;
      for k in 0 to g_num_outputs-1 loop
        if to_output(k).valid = '1' and to_output(k).last = '1' and output_ready(k) = '1' then
          output_busy(k) <= '0';
        end if;
      end loop;

      if i_connect = '1' then
        assert input_busy(i_input) = '0'
          report "crossbar input " & integer'image(i_input) & " is already connected" severity failure;
        input_busy(i_input) <= '1';
        drop(i_input)       <= i_connect_drop;
        output_of(i_input)  <= i_output;
        if i_connect_drop = '0' then
          assert output_busy(i_output) = '0'
            report "crossbar output " & integer'image(i_output) & " is already connected" severity failure;
          output_busy(i_output) <= '1';
          input_of(i_output)    <= i_input;
        end if;
      end if;

      if i_reset = '1' then
        input_busy  <= (others => '0');
        output_busy <= (others => '0');
      end if;
    end if;
  end process;

end architecture;
