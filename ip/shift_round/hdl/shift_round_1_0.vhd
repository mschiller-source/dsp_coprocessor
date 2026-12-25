--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   shift_round_1_0
-- Description: Multiplies a signed number by a power of two and makes it narrower:
--                o_data = i_data * 2**(-(g_base_shift + i_shift))
--              rounded to the nearest, to the even one when it is in the middle, and saturated.
--              i_shift is -16 to 15 and must not change while there is data in the pipeline.
--              A new number in every clock, 5 clocks of latency.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity shift_round_1_0 is
  generic (
    g_in_width   : positive := 32;
    g_out_width  : positive := 27;
    g_base_shift : integer  := 5;
    g_variable   : boolean  := true  -- false: i_shift is not used
  );
  port (
    i_clk        : in  std_logic;
    i_shift      : in  signed(4 downto 0) := (others => '0');
    i_data       : in  signed(g_in_width-1 downto 0);
    o_data       : out signed(g_out_width-1 downto 0);
    o_saturated  : out std_logic  -- with o_data
  );
end entity;

architecture rtl of shift_round_1_0 is

  function f_choose(condition : boolean; a : integer; b : integer) return integer is
  begin
    if condition then
      return a;
    end if;
    return b;
  end function;

  -- The number gets zeros at its end first, so that every shift is one to the right
  constant c_least     : integer  := g_base_shift + f_choose(g_variable, -16, 0);
  constant c_most      : integer  := g_base_shift + f_choose(g_variable, 15, 0);
  constant c_zeros     : natural  := maximum(0, -c_least);
  constant c_width     : positive := maximum(g_in_width + c_zeros, g_out_width);
  constant c_fraction  : positive := 8;  -- bits kept below the point between the two steps

  signal shift         : unsigned(5 downto 0);
  signal coarse        : signed(c_width+c_fraction-1 downto 0);
  signal coarse_rest   : std_logic;  -- a 1 was shifted out
  signal fine          : signed(c_width+c_fraction-1 downto 0);
  signal fine_rest     : std_logic;
  -- What decides about rounding, and whether the rounded number fits: it does if all bits above the output, with its
  -- sign, are the same. Rounding up can change that in both directions.
  constant c_above     : positive := c_width - g_out_width + 2;
  signal whole         : signed(c_width downto 0);
  signal round_up      : std_logic;
  signal above_same    : std_logic;
  signal above_minus_2 : std_logic;  -- fits only after rounding up
  signal below_ones    : std_logic;  -- rounding up carries into the bits above
  signal rounded       : signed(c_width downto 0);
  signal too_large     : std_logic;

begin

  assert c_most + c_zeros < 64 report "g_base_shift is too large" severity failure;

  process (i_clk)
    variable padded  : signed(c_width+c_fraction-1 downto 0);
    variable amount  : natural range 0 to 63;
    variable above   : signed(c_above-1 downto 0);
  begin
    if rising_edge(i_clk) then
      if g_variable then
        shift <= to_unsigned(g_base_shift + c_zeros + to_integer(i_shift), 6);
      else
        shift <= to_unsigned(g_base_shift + c_zeros, 6);
      end if;

      -- By multiples of 8
      padded      := shift_left(resize(i_data, padded'length), c_zeros + c_fraction);
      amount      := 8 * to_integer(shift(5 downto 3));
      coarse      <= shift_right(padded, amount);
      coarse_rest <= '0';
      for k in 0 to minimum(55, padded'high) loop
        if k < amount and padded(k) = '1' then
          coarse_rest <= '1';
        end if;
      end loop;

      -- By 0 to 7
      amount    := to_integer(shift(2 downto 0));
      fine      <= shift_right(coarse, amount);
      fine_rest <= coarse_rest;
      for k in 0 to 6 loop
        if k < amount and coarse(k) = '1' then
          fine_rest <= '1';
        end if;
      end loop;

      whole         <= resize(fine(fine'high downto c_fraction), c_width + 1);
      round_up      <= fine(c_fraction-1) and (fine(c_fraction) or fine_rest or (or fine(c_fraction-2 downto 0)));
      above         := resize(fine(fine'high downto c_fraction+g_out_width-1), c_above);
      above_same    <= '1' when above = 0 or above = -1 else '0';
      above_minus_2 <= '1' when above = -2 else '0';
      below_ones    <= and fine(c_fraction+g_out_width-2 downto c_fraction);

      rounded   <= whole + ('0' & round_up);
      too_large <= not above_same;
      if round_up = '1' and below_ones = '1' then
        too_large <= not (above_minus_2 or (above_same and whole(c_width)));
      end if;

      o_saturated <= too_large;
      o_data      <= rounded(g_out_width-1 downto 0);
      if too_large = '1' then
        o_data      <= (others => not rounded(c_width));
        o_data(g_out_width-1) <= rounded(c_width);
      end if;
    end if;
  end process;

end architecture;
