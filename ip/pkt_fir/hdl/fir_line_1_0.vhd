--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fir_line_1_0
-- Description: A piece of a delay line for samples: a memory in LUTs with 32 words. A word can be read
--              in the clock after it was written, and until the end of the clock in which it is
--              written again.
--              The addresses and i_write come a clock before the data that they are for. Their registers
--              are here, one set for each slice of the memory, so that they can be next to it.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity fir_line_1_0 is
  generic (
    g_width         : positive;
    g_one_address   : boolean  -- the two addresses are the same: only i_write_address is used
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

  -- As many bits as go into one slice, each part with registers of its own for the address. The word goes on to the next
  -- memory in the clock in which it is read, so there is no time to get an address to all of the bits first.
  constant c_part : positive := 13;

begin

  gen_parts : for part in 0 to (g_width + c_part - 1)/c_part - 1 generate
    constant c_first     : natural  := part*c_part;
    constant c_last      : natural  := minimum(g_width, c_first + c_part) - 1;
    type t_ram is array (0 to 31) of std_logic_vector(c_last downto c_first);
    signal ram           : t_ram := (others => (others => '0'));
    attribute ram_style  : string;
    attribute ram_style of ram : signal is "distributed";

    signal write         : std_logic := '0';
    signal write_address : unsigned(4 downto 0) := (others => '0');
    signal read_address  : unsigned(4 downto 0) := (others => '0');
    -- Without this Vivado makes one register out of those of all memories
    attribute keep       : string;
    attribute keep of write         : signal is "true";
    attribute keep of write_address : signal is "true";
  begin

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        write         <= i_write;
        write_address <= i_write_address;
        if write = '1' then
          ram(to_integer(write_address)) <= i_data(c_last downto c_first);
        end if;
      end if;
    end process;

    gen_address : if g_one_address generate
      read_address <= write_address;
    else generate
      signal local : unsigned(4 downto 0) := (others => '0');
      attribute keep of local : signal is "true";
    begin
      process (i_clk)
      begin
        if rising_edge(i_clk) then
          local <= i_read_address;
        end if;
      end process;
      read_address <= local;
    end generate;

    o_data(c_last downto c_first) <= ram(to_integer(read_address));
  end generate;

end architecture;
