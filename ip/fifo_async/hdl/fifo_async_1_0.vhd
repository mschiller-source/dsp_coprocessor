--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fifo_async_1_0
-- Description: FIFO between two clocks of any ratio and phase, small, in distributed RAM. The oldest
--              word is on o_data whenever o_valid is high, and is taken when i_ready is high too, so
--              both sides work like an AXI stream, as those of fifo_sync do.
--              Holds 2**g_depth_log2 words, the output register included. With 16 or more of them one
--              word per clock of the slower side passes without gaps.
--
-- Each side counts its words, and the counts cross in gray code. The input side hears of a word only when
-- it has left the output register, so o_count = 0 means that nothing at all is on its way.
--
-- Both sides have to be in reset at the same time, see sync_reset. They can come out of it in any order.
--
-- The timing constraints are in fifo_async_1_0.xdc, next to this file, and in that of sync_bits.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;

entity fifo_async_1_0 is
  generic (
    g_width      : positive := 64;
    g_depth_log2 : positive range 1 to 6 := 4
  );
  port (
    i_clk_in    : in  std_logic;
    i_reset_in  : in  std_logic;  -- synchronous, active high

    i_data      : in  std_logic_vector(g_width-1 downto 0);
    i_valid     : in  std_logic;
    o_ready     : out std_logic;
    o_count     : out unsigned(g_depth_log2 downto 0);  -- words not taken yet, maybe some clocks late

    i_clk_out   : in  std_logic;
    i_reset_out : in  std_logic;  -- synchronous, active high

    o_data      : out std_logic_vector(g_width-1 downto 0);
    o_valid     : out std_logic;
    i_ready     : in  std_logic
  );
end entity;

architecture rtl of fifo_async_1_0 is

  type t_ram is array (0 to 2**g_depth_log2-1) of std_logic_vector(g_width-1 downto 0);
  signal ram          : t_ram;
  attribute ram_style : string;
  attribute ram_style of ram : signal is "distributed";

  -- Numbers of words since the reset. One bit more than an address has tells full from empty.
  subtype t_number is unsigned(g_depth_log2 downto 0);
  subtype t_gray is std_logic_vector(g_depth_log2 downto 0);

  signal written      : t_number := (others => '0');
  signal written_gray : t_gray;
  signal taken_in     : t_gray;                        -- as i_clk_in sees it
  signal count        : t_number := (others => '0');
  signal ready        : std_logic;
  signal write        : std_logic;

  signal fetched      : t_number := (others => '0');       -- from the RAM to the output register
  signal fetched_next : t_number := to_unsigned(1, g_depth_log2 + 1);
  attribute max_fanout : integer;
  attribute max_fanout of fetched   : signal is 50;         -- these two go to each bit of the RAM
  signal taken_gray   : t_gray;                        -- from the output register
  signal written_out  : t_gray;                        -- as i_clk_out sees it
  signal available    : std_logic := '0';                  -- there is a word in the RAM
  attribute max_fanout of available : signal is 50;
  signal fetch        : std_logic;
  signal out_valid    : std_logic := '0';

  function f_gray(number : t_number) return t_gray is
  begin
    return std_logic_vector(number xor shift_right(number, 1));
  end function;

  function f_number(gray : t_gray) return t_number is
    variable number : t_number;
  begin
    for k in number'range loop
      number(k) := xor gray(gray'high downto k);
    end loop;
    return number;
  end function;

begin

  ------------------------------------------------------------------------------
  -- Input
  ------------------------------------------------------------------------------
  ready   <= not count(g_depth_log2);  -- the top bit is set only when the FIFO is full
  write   <= i_valid and ready;
  o_ready <= ready;
  o_count <= count;

  process (i_clk_in)
  begin
    if rising_edge(i_clk_in) then
      if write = '1' then
        ram(to_integer(written(g_depth_log2-1 downto 0))) <= i_data;
      end if;

      written <= written + write;
      count   <= written - f_number(taken_in) + write;
      if i_reset_in = '1' then
        written <= (others => '0');
        count   <= (others => '0');
      end if;
    end if;
  end process;

  written_gray <= f_gray(written);

  written_to_out : entity dsp_coproc.sync_bits_1_0
    generic map (g_width => t_gray'length)
    port map (
      i_clk_in  => i_clk_in,
      i_bits    => written_gray,
      i_clk_out => i_clk_out,
      o_bits    => written_out
    );

  ------------------------------------------------------------------------------
  -- Output
  ------------------------------------------------------------------------------
  fetch   <= available and (i_ready or not out_valid);
  o_valid <= out_valid;

  process (i_clk_out)
  begin
    if rising_edge(i_clk_out) then
      -- A word that is read here was written long ago: its number had to cross first
      if fetch = '1' then
        o_data <= ram(to_integer(fetched(g_depth_log2-1 downto 0)));
      end if;

      if fetch = '1' then
        fetched      <= fetched_next;
        fetched_next <= fetched_next + 1;
        out_valid    <= '1';
        available    <= '1' when f_gray(fetched_next) /= written_out else '0';
      else
        if i_ready = '1' then
          out_valid  <= '0';
        end if;
        available    <= '1' when f_gray(fetched) /= written_out else '0';
      end if;

      if i_reset_out = '1' then
        fetched      <= (others => '0');
        fetched_next <= to_unsigned(1, fetched_next'length);
        available    <= '0';
        out_valid    <= '0';
      end if;
    end if;
  end process;

  taken_gray <= f_gray(fetched - out_valid);

  taken_to_in : entity dsp_coproc.sync_bits_1_0
    generic map (g_width => t_gray'length)
    port map (
      i_clk_in  => i_clk_out,
      i_bits    => taken_gray,
      i_clk_out => i_clk_in,
      o_bits    => taken_in
    );

end architecture;
