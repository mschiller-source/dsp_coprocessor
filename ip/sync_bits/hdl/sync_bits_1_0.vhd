--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   sync_bits_1_0
-- Description: Takes bits from one clock to another: a register in the old clock, and three in the new
--              one. The clocks can have any ratio and phase.
--
-- The bits do not arrive together. So use it for bits that have nothing to do with each other, or for
-- a number of which only one bit changes at a time (gray code). A bit that changes back too soon can
-- get lost: hold it until there is an answer.
--
-- The timing constraints are in sync_bits_1_0.xdc, next to this file.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.math_real.all;

entity sync_bits_1_0 is
  generic (
    g_width   : positive := 1
  );
  port (
    i_clk_in  : in  std_logic;
    i_bits    : in  std_logic_vector(g_width-1 downto 0);
    i_clk_out : in  std_logic;
    o_bits    : out std_logic_vector(g_width-1 downto 0)
  );
end entity;

architecture rtl of sync_bits_1_0 is

  -- The register in the old clock is a part of this unit: logic between it and the other clock could
  -- give short pulses, and the constraints need to know where the crossing starts
  signal source  : std_logic_vector(g_width-1 downto 0) := (others => '0');
  signal meta    : std_logic_vector(g_width-1 downto 0) := (others => '0');
  -- At 450 MHz one clock is not enough for it to settle: the way to the next register can take most of it
  signal settled : std_logic_vector(g_width-1 downto 0) := (others => '0');
  signal stable  : std_logic_vector(g_width-1 downto 0) := (others => '0');

  -- The constraints find it by its name, so Vivado must not merge it with another one
  attribute dont_touch : string;
  attribute dont_touch of source : signal is "true";
  attribute async_reg : string;
  attribute async_reg of meta    : signal is "true";
  attribute async_reg of settled : signal is "true";
  attribute async_reg of stable  : signal is "true";

  -- synthesis translate_off
  -- In hardware each bit has a delay of its own, and nobody knows which value a register takes that sees
  -- its input change. So in the simulation a bit that has just changed can arrive a clock later.
  type t_times is array (natural range <>) of time;
  signal changed : t_times(g_width-1 downto 0) := (others => 0 ns);
  signal limit   : time := 0 ns;  -- how long the way can take, see the constraints

  function f_seed(name : string) return positive is
    variable seed : natural := 0;
  begin
    for k in name'range loop
      seed := (seed * 31 + character'pos(name(k))) mod 1000003;
    end loop;
    return seed + 1;
  end function;
  -- synthesis translate_on

begin

  o_bits <= stable;

  process (i_clk_in)
  begin
    if rising_edge(i_clk_in) then
      source <= i_bits;
    end if;
  end process;

  process (i_clk_out)
    -- synthesis translate_off
    variable seed_1 : positive := f_seed(rtl'path_name);
    variable seed_2 : positive := 1;
    variable chance : real;
    variable seen   : std_logic_vector(source'range) := (others => '0');  -- by the edge before: that has arrived, however long the clocks stand still
    -- synthesis translate_on
  begin
    if rising_edge(i_clk_out) then
      meta    <= source;
      settled <= meta;
      stable  <= settled;
      -- synthesis translate_off
      for k in source'range loop
        if now - changed(k) < limit and (source(k) xor seen(k)) = '1' then
          uniform(seed_1, seed_2, chance);
          if chance < 0.5 then
            meta(k) <= not source(k);
          end if;
        end if;
      end loop;
      seen := source;
      -- synthesis translate_on
    end if;
  end process;

  -- synthesis translate_off
  process (i_clk_in, i_clk_out, source)
    variable last_in, last_out     : time := 0 ns;
    variable period_in, period_out : time := 0 ns;
    variable before                : std_logic_vector(source'range) := (others => '0');
  begin
    if rising_edge(i_clk_in) then
      period_in := now - last_in;
      last_in   := now;
    end if;
    if rising_edge(i_clk_out) then
      period_out := now - last_out;
      last_out   := now;
    end if;
    limit <= minimum(period_in, period_out);
    for k in source'range loop
      if (source(k) xor before(k)) = '1' then  -- a value after an undefined one is no change
        changed(k) <= now;
      end if;
    end loop;
    before := source;
  end process;
  -- synthesis translate_on

end architecture;
