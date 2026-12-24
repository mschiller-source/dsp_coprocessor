--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   cfar_cells_1_0
-- Description: A delay line that moves only when a cell comes in, and then gives the cell that came
--              i_cells before it, c_cells_latency clocks later. The top bit of a word says that this
--              cell is there. It is 0 for the cells from before the start of the packet.
--
-- The memory is not cleared. The read address starts at -i_cells, and all that is read before it gets
-- to 0 is old.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity cfar_cells_1_0 is
  generic (
    g_width      : positive;               -- with the top bit
    g_depth_log2 : positive;
    g_ram_style  : string
  );
  port (
    i_clk        : in  std_logic;
    i_start      : in  std_logic;          -- before the first cell of a packet, when nothing comes in
    i_cells      : in  unsigned(g_depth_log2-1 downto 0);  -- at most 2**g_depth_log2 - 3

    i_valid      : in  std_logic;
    i_data       : in  std_logic_vector(g_width-1 downto 0);
    o_data       : out std_logic_vector(g_width-1 downto 0)
  );
end entity;

architecture rtl of cfar_cells_1_0 is

  type t_ram is array (0 to 2**g_depth_log2-1) of std_logic_vector(g_width-1 downto 0);
  signal ram           : t_ram;
  attribute ram_style  : string;
  attribute ram_style of ram : signal is g_ram_style;

  subtype t_address is unsigned(g_depth_log2-1 downto 0);
  constant c_last      : t_address := (others => '1');
  signal write_address : t_address := (others => '0');
  signal read_address  : t_address := (others => '0');
  signal read          : std_logic := '0';  -- a clock after the word was written, so that i_cells can be 0
  signal old           : std_logic := '0';  -- the word at read_address is not of this packet
  signal old_1         : std_logic;
  signal old_2         : std_logic;
  signal word_1        : std_logic_vector(g_width-1 downto 0);
  signal word_2        : std_logic_vector(g_width-1 downto 0);

begin

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if i_valid = '1' then
        ram(to_integer(write_address)) <= i_data;
      end if;
      word_1 <= ram(to_integer(read_address));
      word_2 <= word_1;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      read  <= i_valid;
      old_1 <= old;
      old_2 <= old_1;
      if i_valid = '1' then
        write_address <= write_address + 1;
      end if;
      if read = '1' then
        read_address <= read_address + 1;
        if read_address = c_last then
          old <= '0';
        end if;
      end if;
      if i_start = '1' then
        write_address <= (others => '0');
        read_address  <= 0 - i_cells;
        old           <= or i_cells;
      end if;
    end if;
  end process;

  o_data <= (word_2(g_width-1) and not old_2) & word_2(g_width-2 downto 0);

end architecture;
