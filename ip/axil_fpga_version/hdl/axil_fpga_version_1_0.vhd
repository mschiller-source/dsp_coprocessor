--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axil_fpga_version_1_0
-- Description: Tells software which bitstream is in the FPGA: from which commit, when and how it was made
--
-- Everything is in one block RAM, see fpga_version_memory_1_0. vivado/fpga_version.tcl writes the file with its contents.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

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

  -- s_take: the address is taken. s_memory: the word goes to the output register of the RAM.
  type t_state is (s_idle, s_take, s_memory, s_answer);
  signal state      : t_state := s_idle;
  signal address    : std_logic_vector(8 downto 0) := (others => '0');

  signal take_write : std_logic := '0';
  signal bvalid     : std_logic := '0';

begin

  o_axil.awready <= take_write;
  o_axil.wready  <= take_write;
  o_axil.bresp   <= c_axil_okay;
  o_axil.bvalid  <= bvalid;
  o_axil.arready <= '1' when state = s_take else '0';
  o_axil.rresp   <= c_axil_okay;
  o_axil.rvalid  <= '1' when state = s_answer else '0';

  memory : entity dsp_coproc.fpga_version_memory_1_0
    generic map (g_file => g_file)
    port map (
      i_clk     => i_clk,
      i_enable  => '1',  -- a clock that always runs
      i_address => address,
      o_word    => o_axil.rdata
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      case state is
        when s_idle =>
          address <= i_axil.araddr(10 downto 2);  -- it stays until the answer has gone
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
