--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   sync_handshake_1_0
-- Description: Takes a word from one clock to another one, of any ratio and phase, and then the next one.
--              For values that belong together and do not change often: settings, counters, times.
--              For a stream of words use fifo_async.
--
-- The word stands still in a register of i_clk_in. A flag that toggles says that there is a new one, and
-- crosses through sync_bits. When it has arrived, the other side takes all bits of the word at once and
-- sends the flag back. Only then o_ready goes high again and the register can change.
--
-- A reset does not touch the flags. If it set them to 0, the side that is reset later could see one
-- toggle, and take the old word a second time. So both sides always agree, whichever is reset, and when.
-- The input side also waits until the output side is out of its reset, so no word gets lost there.
-- Both have to be in reset at the same time, see sync_reset: then nothing from before it comes out after
-- it. They can come out of it in any order.
--
-- The timing constraints are in sync_handshake_1_0.xdc, next to this file, and in that of sync_bits.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;

entity sync_handshake_1_0 is
  generic (
    g_width     : positive
  );
  port (
    i_clk_in    : in  std_logic;
    i_reset_in  : in  std_logic;  -- synchronous, active high

    i_data      : in  std_logic_vector(g_width-1 downto 0);
    i_valid     : in  std_logic;
    o_ready     : out std_logic;  -- the word before has arrived, and the other side is not in reset

    i_clk_out   : in  std_logic;
    i_reset_out : in  std_logic;  -- synchronous, active high

    o_data      : out std_logic_vector(g_width-1 downto 0);  -- stays until the next word
    o_valid     : out std_logic   -- one clock for each word
  );
end entity;

architecture rtl of sync_handshake_1_0 is

  signal ready         : std_logic := '0';
  signal held          : std_logic_vector(g_width-1 downto 0) := (others => '0');
  signal sent          : std_logic := '0';  -- toggles with each word that is taken
  signal received_in   : std_logic;         -- as i_clk_in sees it
  signal reset_out_in  : std_logic;

  signal sent_out      : std_logic;         -- as i_clk_out sees it
  signal received      : std_logic := '0';  -- follows sent_out
  signal arrived       : std_logic_vector(g_width-1 downto 0) := (others => '0');
  signal arrived_valid : std_logic := '0';

  -- The constraints find them by their names, so Vivado must not merge them with other registers or move them into a DSP
  attribute dont_touch : string;
  attribute dont_touch of held    : signal is "true";
  attribute dont_touch of arrived : signal is "true";

begin

  o_ready <= ready;
  o_data  <= arrived;
  o_valid <= arrived_valid;

  ------------------------------------------------------------------------------
  -- Input
  ------------------------------------------------------------------------------
  process (i_clk_in)
  begin
    if rising_edge(i_clk_in) then
      ready <= (sent xnor received_in) and not reset_out_in and not i_reset_in;
      if i_valid = '1' and ready = '1' and i_reset_in = '0' then
        held  <= i_data;
        sent  <= not sent;
        ready <= '0';
      end if;
    end if;
  end process;

  sent_to_out : entity dsp_coproc.sync_bits_1_0
    port map (
      i_clk_in  => i_clk_in,
      i_bits(0) => sent,
      i_clk_out => i_clk_out,
      o_bits(0) => sent_out
    );

  ------------------------------------------------------------------------------
  -- Output
  ------------------------------------------------------------------------------
  process (i_clk_out)
  begin
    if rising_edge(i_clk_out) then
      received      <= sent_out;
      arrived_valid <= '0';
      -- In reset a word is dropped, but its flag still goes back. The xor does not take an undefined flag for a new word:
      -- a simulation can have an edge at time 0, before the registers have their starting values.
      if (sent_out xor received) = '1' and i_reset_out = '0' then
        arrived       <= held;
        arrived_valid <= '1';
      end if;
    end if;
  end process;

  received_to_in : entity dsp_coproc.sync_bits_1_0
    generic map (g_width => 2)
    port map (
      i_clk_in  => i_clk_out,
      i_bits(0) => received,
      i_bits(1) => i_reset_out,
      i_clk_out => i_clk_in,
      o_bits(0) => received_in,
      o_bits(1) => reset_out_in
    );

end architecture;
