--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fifo_sync_1_0
-- Description: FIFO with one clock. The oldest word is on o_data whenever o_valid is high, and is
--              taken when i_ready is high too, so both sides work like an AXI stream.
--              Two clocks from input to output. The RAM has a registered read, so it can be
--              distributed, block or UltraRAM. Holds 2**g_depth_log2 words, and one more in the
--              output register.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity fifo_sync_1_0 is
  generic (
    g_width      : positive := 64;
    g_depth_log2 : positive := 5;
    g_ram_style  : string   := "auto"  -- auto, distributed, block or ultra
  );
  port (
    i_clk   : in  std_logic;
    i_reset : in  std_logic;  -- synchronous, active high, empties the FIFO

    i_data  : in  std_logic_vector(g_width-1 downto 0);
    i_valid : in  std_logic;
    o_ready : out std_logic;

    o_data  : out std_logic_vector(g_width-1 downto 0);
    o_valid : out std_logic;
    i_ready : in  std_logic;

    o_count : out unsigned(g_depth_log2 downto 0)  -- words inside, output register included
  );
end entity;

architecture rtl of fifo_sync_1_0 is

  type t_ram is array (0 to 2**g_depth_log2-1) of std_logic_vector(g_width-1 downto 0);
  signal ram       : t_ram;
  attribute ram_style : string;
  attribute ram_style of ram : signal is g_ram_style;

  signal wr_ptr    : unsigned(g_depth_log2-1 downto 0) := (others => '0');
  signal rd_ptr    : unsigned(g_depth_log2-1 downto 0) := (others => '0');
  signal ram_count : unsigned(g_depth_log2 downto 0)   := (others => '0');
  signal ram_valid : std_logic := '0';  -- ram_count is not 0. In a register, as every bit of o_data waits for it.
  signal count     : unsigned(g_depth_log2 downto 0)   := (others => '0');
  signal out_valid : std_logic := '0';
  signal ready     : std_logic;
  signal write     : std_logic;
  signal fetch     : std_logic;  -- the next word goes from the RAM to the output register

begin

  ready   <= not ram_count(g_depth_log2);  -- the top bit is set only when the RAM is full
  write   <= i_valid and ready;
  fetch   <= ram_valid and (i_ready or not out_valid);

  o_ready <= ready;
  o_valid <= out_valid;
  o_count <= count;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if write = '1' then
        ram(to_integer(wr_ptr)) <= i_data;
      end if;
      if fetch = '1' then
        o_data <= ram(to_integer(rd_ptr));
      end if;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if write = '1' then
        wr_ptr <= wr_ptr + 1;
      end if;
      if fetch = '1' then
        rd_ptr    <= rd_ptr + 1;
        out_valid <= '1';
      elsif i_ready = '1' then
        out_valid <= '0';
      end if;

      if write = '1' and fetch = '0' then
        ram_count <= ram_count + 1;
        ram_valid <= '1';
      elsif write = '0' and fetch = '1' then
        ram_count <= ram_count - 1;
        ram_valid <= '0' when ram_count = 1 else '1';
      end if;
      if write = '1' and (out_valid and i_ready) = '0' then
        count <= count + 1;
      elsif write = '0' and (out_valid and i_ready) = '1' then
        count <= count - 1;
      end if;

      if i_reset = '1' then
        wr_ptr    <= (others => '0');
        rd_ptr    <= (others => '0');
        ram_count <= (others => '0');
        ram_valid <= '0';
        count     <= (others => '0');
        out_valid <= '0';
      end if;
    end if;
  end process;

end architecture;
