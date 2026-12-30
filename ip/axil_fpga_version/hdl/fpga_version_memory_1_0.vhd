--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fpga_version_memory_1_0
-- Description: The block RAM that says which bitstream is in the FPGA, for axil_fpga_version and fpga_version_registers
--
-- It has 512 words of 32 bits, and gets them from a file with a line for each, 8 hex digits, which vivado/fpga_version.tcl
-- writes. Without a file all words are 0.
--
-- None of it is a constant in the logic. So the logic is the same for every commit, and with it the timing.
--
-- A clock with a pulse that is too short can change what is in an enabled block RAM, also without a write (UG473). So where the
-- clock can do that, i_enable must only be high while somebody reads. No other pin of the RAM is enabled without it.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use std.textio.all;

entity fpga_version_memory_1_0 is
  generic (
    g_file    : string := ""  -- with the contents, or "" for zeros
  );
  port (
    i_clk     : in  std_logic;
    i_enable  : in  std_logic;
    i_address : in  std_logic_vector(8 downto 0);
    o_word    : out std_logic_vector(31 downto 0)  -- two clocks later. Without i_enable it stays
  );
end entity;

architecture rtl of fpga_version_memory_1_0 is

  type t_words is array (0 to 2**i_address'length-1) of std_logic_vector(31 downto 0);

  impure function f_contents return t_words is
    file     words  : text;
    variable row    : line;
    variable result : t_words := (others => (others => '0'));
  begin
    if g_file'length > 0 then
      file_open(words, g_file, read_mode);
      for k in result'range loop
        readline(words, row);
        hread(row, result(k));
      end loop;
      file_close(words);
    end if;
    return result;
  end function;

  signal words      : t_words := f_contents;
  attribute ram_style : string;
  attribute ram_style of words : signal is "block";
  attribute dont_touch : string;
  -- Without this Vivado puts logic with registers of its own before the enable of the RAM, to save power. The synthesis says that it ignores this for a
  -- memory (Synth 8-6026), but the RAM has the attribute then, and opt_design leaves it alone.
  attribute dont_touch of words : signal is "true";

  -- Nobody writes to the RAM. But synthesis must not know that, or it makes logic of all bits that do not change.
  signal never      : std_logic;
  attribute dont_touch of never : signal is "true";

  -- It would know it too if the data for that were constant. The address is there anyway.
  signal data       : std_logic_vector(31 downto 0);

  signal word       : std_logic_vector(31 downto 0) := (others => '0');
  signal word_2     : std_logic_vector(31 downto 0) := (others => '0');

begin

  never  <= '0';
  o_word <= word_2;

  process (all)
  begin
    for k in data'range loop
      data(k) <= i_address(k mod i_address'length);
    end loop;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if i_enable = '1' then
        if never = '1' then
          words(to_integer(unsigned(i_address))) <= data;
        end if;
        word <= words(to_integer(unsigned(i_address)));
      end if;
      word_2 <= word;  -- a register in the RAM
    end if;
  end process;

end architecture;
