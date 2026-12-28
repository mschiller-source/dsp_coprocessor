--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fir_coeff_memory_1_0
-- Description: The coefficients of the taps that work in the same clock, in block RAM: a word has one
--              for each of them. They are written one by one.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity fir_coeff_memory_1_0 is
  generic (
    g_columns       : positive;
    -- What set 0 has from the beginning: element phase*g_columns + column. What is missing is 0
    g_init          : integer_vector := (0 => 0)
  );
  port (
    i_clk           : in  std_logic;
    i_write         : in  std_logic_vector(0 to g_columns-1);
    i_write_address : in  unsigned(6 downto 0);  -- set and phase
    i_write_data    : in  signed(17 downto 0);
    i_read_address  : in  unsigned(6 downto 0);
    o_data          : out std_logic_vector(18*g_columns-1 downto 0)  -- 2 clocks later
  );
end entity;

architecture rtl of fir_coeff_memory_1_0 is

  -- Always 8 sets: the smallest block RAM has room for more than that
  type t_ram is array (0 to 127) of std_logic_vector(18*g_columns-1 downto 0);

  function f_init return t_ram is
    variable result : t_ram := (others => (others => '0'));
  begin
    for k in 0 to g_init'length-1 loop
      result(k/g_columns)(18*(k mod g_columns)+17 downto 18*(k mod g_columns)) :=
        std_logic_vector(to_signed(g_init(g_init'low + k), 18));
    end loop;
    return result;
  end function;

  signal ram           : t_ram := f_init;
  attribute ram_style  : string;
  attribute ram_style of ram : signal is "block";
  signal data          : std_logic_vector(18*g_columns-1 downto 0);

begin

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      for k in 0 to g_columns-1 loop
        if i_write(k) = '1' then
          ram(to_integer(i_write_address))(18*k+17 downto 18*k) <= std_logic_vector(i_write_data);
        end if;
      end loop;
      data   <= ram(to_integer(i_read_address));
      o_data <= data;
    end if;
  end process;

end architecture;
