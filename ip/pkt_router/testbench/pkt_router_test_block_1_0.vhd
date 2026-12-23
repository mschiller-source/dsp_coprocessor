--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_router_test_block_1_0
-- Description: Simulation only. A block with 1 or 2 inputs and 1 or 2 outputs for the test of the
--              router, simple enough to predict in Python:
--                first output   the first input, plus the second input if there is one, plus g_add
--                second output  the first output, inverted
--              Header words of the first input go to both outputs unchanged.
--              Holds up to g_depth beats, like a block with a long pipeline.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;

entity pkt_router_test_block_1_0 is
  generic (
    g_two_inputs  : boolean := false;
    g_two_outputs : boolean := false;
    g_add         : natural := 0;
    g_depth_log2  : positive := 4
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;
    i_in_1        : in  t_stream;
    o_in_1_ready  : out std_logic;
    i_in_2        : in  t_stream := c_stream_idle;
    o_in_2_ready  : out std_logic;
    o_out_1       : out t_stream;
    i_out_1_ready : in  std_logic;
    o_out_2       : out t_stream;
    i_out_2_ready : in  std_logic := '1'
  );
end entity;

architecture sim of pkt_router_test_block_1_0 is

  signal inputs_valid : std_logic;
  signal fifo_ready   : std_logic;
  signal fifo_in      : std_logic_vector(c_word_width+c_tuser_width downto 0);
  signal fifo_out     : std_logic_vector(c_word_width+c_tuser_width downto 0);
  signal out_valid    : std_logic;
  signal out_ready    : std_logic;
  signal sent         : std_logic_vector(1 to 2) := "00";  -- this beat has left on this output
  signal result       : t_stream;

begin

  inputs_valid <= i_in_1.valid and i_in_2.valid when g_two_inputs else i_in_1.valid;
  o_in_1_ready <= fifo_ready and inputs_valid;
  o_in_2_ready <= fifo_ready and inputs_valid when g_two_inputs else '0';

  process (all)
    variable sum : unsigned(c_word_width-1 downto 0);
  begin
    sum := unsigned(i_in_1.data);
    if i_in_1.user(c_tuser_header) = '0' then
      sum := sum + g_add;
      if g_two_inputs then
        sum := sum + unsigned(i_in_2.data);
      end if;
    end if;
    fifo_in <= i_in_1.last & i_in_1.user & std_logic_vector(sum);
  end process;

  fifo : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => fifo_in'length, g_depth_log2 => g_depth_log2)
    port map (
      i_clk   => i_clk,
      i_reset => i_reset,
      i_data  => fifo_in,
      i_valid => inputs_valid,
      o_ready => fifo_ready,
      o_data  => fifo_out,
      o_valid => out_valid,
      i_ready => out_ready,
      o_count => open
    );

  result.data  <= fifo_out(c_word_width-1 downto 0);
  result.user  <= fifo_out(c_word_width+c_tuser_width-1 downto c_word_width);
  result.last  <= fifo_out(fifo_out'high);
  result.valid <= out_valid;

  process (all)
  begin
    o_out_1       <= result;
    o_out_1.valid <= out_valid and not sent(1);
    o_out_2       <= c_stream_idle;
    if g_two_outputs then
      o_out_2       <= result;
      o_out_2.valid <= out_valid and not sent(2);
      if result.user(c_tuser_header) = '0' then
        o_out_2.data <= not result.data;
      end if;
      out_ready <= (sent(1) or i_out_1_ready) and (sent(2) or i_out_2_ready);
    else
      out_ready <= i_out_1_ready;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if g_two_outputs and out_valid = '1' then
        if out_ready = '1' then
          sent <= "00";
        else
          sent(1) <= sent(1) or i_out_1_ready;
          sent(2) <= sent(2) or i_out_2_ready;
        end if;
      end if;
      if g_two_inputs and inputs_valid = '1' and fifo_ready = '1' then
        assert i_in_1.last = i_in_2.last
          report "the packets on the two inputs do not have the same length" severity failure;
        assert i_in_1.user(c_tuser_header) = i_in_2.user(c_tuser_header)
          report "the headers on the two inputs do not have the same length" severity failure;
      end if;
      if i_reset = '1' then
        sent <= "00";
      end if;
    end if;
  end process;

end architecture;
