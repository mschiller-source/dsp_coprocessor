--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   sync_reset_1_0
-- Description: The resets of two clocks that exchange data. A reset of either one, however short,
--              resets both, and they come out of it in a fixed order: b first, and a when it knows that
--              b is out. So software, which talks to clock a, gets no answer before both are.
--
-- What crosses between two clocks counts words and events on both sides, so one side alone must never
-- start again from 0. Each side that is reset therefore asks the other one to reset too, and stays in
-- reset until the answer comes. The answer waits until all registers behind the reset have their
-- starting values, so the copies of them on the other side have them as well.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;

entity sync_reset_1_0 is
  port (
    i_clk_a   : in  std_logic;
    i_reset_a : in  std_logic;  -- synchronous, active high. One clock is enough.
    o_reset_a : out std_logic;

    i_clk_b   : in  std_logic;
    i_reset_b : in  std_logic;
    o_reset_b : out std_logic
  );
end entity;

architecture rtl of sync_reset_1_0 is

  -- Clocks from the start of a reset to the answer. A pointer in a crossing needs two: one for itself, and
  -- one for the register that the other clock looks at.
  constant c_settle     : positive := 4;
  subtype  t_since is std_logic_vector(c_settle-1 downto 0);

  signal reset_a        : std_logic := '1';
  signal wanted_a       : std_logic := '0';  -- a request has to wait until the answer before it is gone
  signal request_a      : std_logic := '1';
  signal request_a_in_b : std_logic;
  signal since_a        : t_since := (others => '0');
  signal answer_a       : std_logic;
  signal answer_a_in_b  : std_logic;

  signal reset_b        : std_logic := '1';
  signal reset_b_in_a   : std_logic;
  signal wanted_b       : std_logic := '0';
  signal request_b      : std_logic := '1';
  signal request_b_in_a : std_logic;
  signal since_b        : t_since := (others => '0');
  signal answer_b       : std_logic;
  signal answer_b_in_a  : std_logic;

  procedure p_request(reset, answer : in std_logic; signal wanted, request : inout std_logic) is
  begin
    if request = '1' then
      if answer = '1' and reset = '0' then
        request <= '0';
      end if;
    elsif reset = '1' or wanted = '1' then
      wanted  <= answer;
      request <= not answer;
    end if;
  end procedure;

begin

  o_reset_a <= reset_a;
  o_reset_b <= reset_b;
  answer_a  <= request_b_in_a and reset_a and since_a(c_settle-1);
  answer_b  <= request_a_in_b and reset_b and since_b(c_settle-1);

  process (i_clk_a)
  begin
    if rising_edge(i_clk_a) then
      p_request(i_reset_a, answer_b_in_a, wanted_a, request_a);
      reset_a <= i_reset_a or wanted_a or request_a or request_b_in_a or reset_b_in_a;
      since_a <= since_a(c_settle-2 downto 0) & '1' when reset_a = '1' else (others => '0');
    end if;
  end process;

  process (i_clk_b)
  begin
    if rising_edge(i_clk_b) then
      p_request(i_reset_b, answer_a_in_b, wanted_b, request_b);
      reset_b <= i_reset_b or wanted_b or request_b or request_a_in_b;
      since_b <= since_b(c_settle-2 downto 0) & '1' when reset_b = '1' else (others => '0');
    end if;
  end process;

  a_to_b : entity dsp_coproc.sync_bits_1_0
    generic map (g_width => 2)
    port map (
      i_clk_in  => i_clk_a,
      i_bits(0) => request_a,
      i_bits(1) => answer_a,
      i_clk_out => i_clk_b,
      o_bits(0) => request_a_in_b,
      o_bits(1) => answer_a_in_b
    );

  b_to_a : entity dsp_coproc.sync_bits_1_0
    generic map (g_width => 3)
    port map (
      i_clk_in  => i_clk_b,
      i_bits(0) => request_b,
      i_bits(1) => answer_b,
      i_bits(2) => reset_b,
      i_clk_out => i_clk_a,
      o_bits(0) => request_b_in_a,
      o_bits(1) => answer_b_in_a,
      o_bits(2) => reset_b_in_a
    );

end architecture;
