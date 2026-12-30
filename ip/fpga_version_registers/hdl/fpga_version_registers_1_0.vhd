--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fpga_version_registers_1_0
-- Description: Tells software which bitstream is in the FPGA, as axil_fpga_version does, but on the simple bus that the FPGA
--              images of USRPs have for additions: 32 bits to write and 64 to read, each at 256 addresses.
--
--   Write, from g_base on
--     0         bits 8:0: number of the word that is wanted
--   Read, from g_base on
--     0         "FPGV", major and minor version with 16 bits each
--     1         bit 63: the word is there. Bits 40:32: its number. Bits 31:0: the word, 0 until it is there
--
-- The clock of a radio stops, and has pulses that are too short, when software chooses another rate. In an enabled block RAM such a
-- pulse can change the contents. So the RAM is enabled for a single clock after a write, and never else: software writes nothing here
-- while the clock changes. The address has settled a clock before that already.
--
-- There is no reset, as nothing here can hang: whatever has happened, the next write starts from the beginning.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;

entity fpga_version_registers_1_0 is
  generic (
    g_base          : natural := 128;  -- the first of 2 addresses
    g_file          : string  := ""    -- with the contents, see fpga_version_memory_1_0, or "" for zeros
  );
  port (
    i_clk           : in  std_logic;

    i_write         : in  std_logic;
    i_write_address : in  std_logic_vector(7 downto 0);
    i_write_data    : in  std_logic_vector(31 downto 0);
    i_read_address  : in  std_logic_vector(7 downto 0);
    o_read_data     : out std_logic_vector(63 downto 0)  -- a clock later. 0 for the addresses of others
  );
end entity;

architecture rtl of fpga_version_registers_1_0 is

  constant c_name  : std_logic_vector(63 downto 0) := x"46504756" & x"0001" & x"0000";  -- "FPGV", version 1.0

  signal number    : std_logic_vector(8 downto 0) := (others => '0');
  -- Where the word is, in the clocks after the write: the number has settled, the RAM is enabled, the word goes to its output register
  signal settled   : std_logic := '0';
  signal enable    : std_logic := '0';
  signal read      : std_logic := '0';
  signal there     : std_logic := '0';
  signal word      : std_logic_vector(31 downto 0);

begin

  assert g_base <= 254 report "there are not enough addresses" severity failure;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      settled <= '0';
      enable  <= settled;
      read    <= enable;
      if read = '1' then
        there <= '1';
      end if;

      -- What is still on its way for the word before must not count for this one
      if i_write = '1' and unsigned(i_write_address) = g_base then
        number  <= i_write_data(8 downto 0);
        settled <= '1';
        enable  <= '0';
        read    <= '0';
        there   <= '0';
      end if;

      o_read_data <= (others => '0');
      case to_integer(unsigned(i_read_address)) - g_base is
        when 0 =>
          o_read_data <= c_name;
        when 1 =>
          o_read_data(63)           <= there;
          o_read_data(40 downto 32) <= number;
          if there = '1' then
            o_read_data(31 downto 0) <= word;
          end if;
        when others => null;
      end case;
    end if;
  end process;

  memory : entity dsp_coproc.fpga_version_memory_1_0
    generic map (g_file => g_file)
    port map (
      i_clk     => i_clk,
      i_enable  => enable,
      i_address => number,
      o_word    => word
    );

end architecture;
