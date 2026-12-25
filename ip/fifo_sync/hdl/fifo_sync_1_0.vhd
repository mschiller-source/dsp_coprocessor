--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fifo_sync_1_0
-- Description: FIFO with one clock. The oldest word is on o_data whenever o_valid is high, and is
--              taken when i_ready is high too, so both sides work like an AXI stream.
--              Two clocks from input to output. The RAM has a registered read, so it can be
--              distributed, block or UltraRAM. Holds 2**g_depth_log2 words, and one more in the
--              output register.
--
-- With g_slow_ram it is for a large RAM that takes most of a clock to give a word. That then goes through two
-- registers to a small RAM with the output register behind it, so it takes six clocks from input to output, and
-- 16 more words have room.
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
    g_ram_style  : string   := "auto";  -- auto, distributed, block or ultra
    g_slow_ram   : boolean  := false   -- for UltraRAM with a fast clock. Needs g_depth_log2 of 5 or more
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

    o_count : out unsigned(g_depth_log2 downto 0)  -- words inside, with all registers
  );
end entity;

architecture rtl of fifo_sync_1_0 is

  type t_ram is array (natural range <>) of std_logic_vector(g_width-1 downto 0);
  signal ram       : t_ram(0 to 2**g_depth_log2-1);
  attribute ram_style : string;
  attribute ram_style of ram : signal is g_ram_style;

  signal wr_ptr    : unsigned(g_depth_log2-1 downto 0) := (others => '0');
  signal rd_ptr    : unsigned(g_depth_log2-1 downto 0) := (others => '0');
  attribute max_fanout : integer;
  attribute max_fanout of rd_ptr : signal is 50;  -- it goes to each bit of a distributed RAM
  signal ram_count : unsigned(g_depth_log2 downto 0)   := (others => '0');
  signal ram_valid : std_logic := '0';  -- ram_count is not 0. In a register, as every bit of o_data waits for it.
  signal count     : unsigned(g_depth_log2 downto 0)   := (others => '0');
  signal out_valid : std_logic := '0';
  signal ready     : std_logic;
  signal write     : std_logic;
  signal fetch     : std_logic;  -- the next word leaves the RAM
  signal ram_data  : std_logic_vector(g_width-1 downto 0);  -- a clock after fetch

begin

  ready   <= not ram_count(g_depth_log2);  -- the top bit is set only when the RAM is full
  write   <= i_valid and ready;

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
        ram_data <= ram(to_integer(rd_ptr));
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
        rd_ptr <= rd_ptr + 1;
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
      end if;
    end if;
  end process;

  gen_output : if not g_slow_ram generate

    -- The register of the RAM is the output
    fetch  <= ram_valid and (i_ready or not out_valid);
    o_data <= ram_data;

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        if fetch = '1' then
          out_valid <= '1';
        elsif i_ready = '1' then
          out_valid <= '0';
        end if;
        if i_reset = '1' then
          out_valid <= '0';
        end if;
      end if;
    end process;

  else generate

    constant c_small_log2 : positive := 4;
    signal small          : t_ram(0 to 2**c_small_log2-1);
    attribute ram_style of small : signal is "distributed";
    signal small_wr_ptr   : unsigned(c_small_log2-1 downto 0) := (others => '0');
    signal small_rd_ptr   : unsigned(c_small_log2-1 downto 0) := (others => '0');
    signal small_count    : unsigned(c_small_log2 downto 0) := (others => '0');
    signal small_valid    : std_logic := '0';  -- small_count is not 0
    signal small_fetch    : std_logic;
    signal reserved       : unsigned(c_small_log2 downto 0) := (others => '0');  -- places in it, from fetch on

    signal valid_delay    : std_logic_vector(1 to 3) := (others => '0');
    signal data_1         : std_logic_vector(g_width-1 downto 0);  -- Vivado makes it the output register of the RAM
    signal data_2         : std_logic_vector(g_width-1 downto 0);
    attribute dont_touch  : string;
    attribute dont_touch of data_2 : signal is "true";  -- and this one must not get into the RAM too

  begin

    assert g_depth_log2 >= 5 report "g_slow_ram needs g_depth_log2 of 5 or more" severity failure;

    -- No i_ready here: a word leaves the RAM when it has a place in the small one
    fetch       <= ram_valid and not reserved(c_small_log2);
    small_fetch <= small_valid and (i_ready or not out_valid);

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        data_1      <= ram_data;
        data_2      <= data_1;
        valid_delay <= fetch & valid_delay(1 to 2);
        if valid_delay(3) = '1' then
          small(to_integer(small_wr_ptr)) <= data_2;
          small_wr_ptr <= small_wr_ptr + 1;
        end if;

        if small_fetch = '1' then
          o_data       <= small(to_integer(small_rd_ptr));
          small_rd_ptr <= small_rd_ptr + 1;
          out_valid    <= '1';
        elsif i_ready = '1' then
          out_valid    <= '0';
        end if;

        if valid_delay(3) = '1' and small_fetch = '0' then
          small_count <= small_count + 1;
          small_valid <= '1';
        elsif valid_delay(3) = '0' and small_fetch = '1' then
          small_count <= small_count - 1;
          small_valid <= '0' when small_count = 1 else '1';
        end if;
        if fetch = '1' and small_fetch = '0' then
          reserved <= reserved + 1;
        elsif fetch = '0' and small_fetch = '1' then
          reserved <= reserved - 1;
        end if;

        if i_reset = '1' then
          valid_delay  <= (others => '0');
          small_wr_ptr <= (others => '0');
          small_rd_ptr <= (others => '0');
          small_count  <= (others => '0');
          small_valid  <= '0';
          reserved     <= (others => '0');
          out_valid    <= '0';
        end if;
      end if;
    end process;

  end generate;

end architecture;
