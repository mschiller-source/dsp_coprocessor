--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fir_line_1_0
-- Description: A piece of a delay line for samples: a memory in LUTs with 32 words. A word can be read
--              in the clock after it was written, and until the end of the clock in which it is
--              written again.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity fir_line_1_0 is
  generic (
    g_width         : positive
  );
  port (
    i_clk           : in  std_logic;
    i_write         : in  std_logic;
    i_write_address : in  unsigned(4 downto 0);
    i_data          : in  std_logic_vector(g_width-1 downto 0);
    i_read_address  : in  unsigned(4 downto 0);
    o_data          : out std_logic_vector(g_width-1 downto 0)  -- without a register
  );
end entity;

architecture rtl of fir_line_1_0 is

  type t_ram is array (0 to 31) of std_logic_vector(g_width-1 downto 0);
  signal ram           : t_ram := (others => (others => '0'));
  attribute ram_style  : string;
  attribute ram_style of ram : signal is "distributed";

begin

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if i_write = '1' then
        ram(to_integer(i_write_address)) <= i_data;
      end if;
    end if;
  end process;

  o_data <= ram(to_integer(i_read_address));

end architecture;
