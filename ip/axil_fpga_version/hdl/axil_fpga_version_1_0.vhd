--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axil_fpga_version_1_0
-- Description: Tells software which bitstream is in the FPGA: from which commit, when and how it was made
--
-- Everything is in one block RAM, which gets its contents from a file. It has 512 lines, each with a word of 32 bits as 8
-- hex digits, and vivado/fpga_version.tcl writes it. Without a file all words are 0.
--
-- None of it is a constant in the logic. So the logic is the same for every commit, and with it the timing.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use std.textio.all;

library dsp_coproc;
use dsp_coproc.pkg_axil_1_0.all;

entity axil_fpga_version_1_0 is
  generic (
    g_file  : string := ""  -- with the contents, or "" for zeros
  );
  port (
    i_clk   : in  std_logic;
    i_reset : in  std_logic;  -- synchronous, active high

    i_axil  : in  t_axil_to_slave;
    o_axil  : out t_axil_from_slave
  );
end entity;

architecture rtl of axil_fpga_version_1_0 is

  constant c_words_log2 : positive := 9;
  type t_words is array (0 to 2**c_words_log2-1) of std_logic_vector(31 downto 0);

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

  -- Nobody writes to the RAM. But synthesis must not know that, or it makes logic of all bits that do not change.
  signal never      : std_logic;
  attribute dont_touch : string;
  attribute dont_touch of never : signal is "true";

  -- s_take: the address is taken. s_memory: the word goes to the output register of the RAM.
  type t_state is (s_idle, s_take, s_memory, s_answer);
  signal state      : t_state := s_idle;
  signal address    : unsigned(c_words_log2-1 downto 0) := (others => '0');
  signal word       : std_logic_vector(31 downto 0) := (others => '0');
  signal word_2     : std_logic_vector(31 downto 0) := (others => '0');

  signal take_write : std_logic := '0';
  signal bvalid     : std_logic := '0';

begin

  never <= '0';

  o_axil.awready <= take_write;
  o_axil.wready  <= take_write;
  o_axil.bresp   <= c_axil_okay;
  o_axil.bvalid  <= bvalid;
  o_axil.arready <= '1' when state = s_take else '0';
  o_axil.rdata   <= word_2;
  o_axil.rresp   <= c_axil_okay;
  o_axil.rvalid  <= '1' when state = s_answer else '0';

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if never = '1' then
        words(to_integer(address)) <= i_axil.wdata;
      end if;
      word   <= words(to_integer(address));
      word_2 <= word;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      case state is
        when s_idle =>
          address <= unsigned(i_axil.araddr(c_words_log2+1 downto 2));  -- it stays until the answer has gone
          if i_axil.arvalid = '1' then
            state <= s_take;
          end if;
        when s_take =>
          state <= s_memory;
        when s_memory =>
          state <= s_answer;
        when s_answer =>
          if i_axil.rready = '1' then
            state <= s_idle;
          end if;
      end case;

      -- A write does nothing, but it gets its answer. Address and data are taken together.
      take_write <= i_axil.awvalid and i_axil.wvalid and not take_write and not bvalid;
      if take_write = '1' then
        bvalid <= '1';
      elsif i_axil.bready = '1' then
        bvalid <= '0';
      end if;

      if i_reset = '1' then
        state      <= s_idle;
        take_write <= '0';
        bvalid     <= '0';
      end if;
    end if;
  end process;

end architecture;
