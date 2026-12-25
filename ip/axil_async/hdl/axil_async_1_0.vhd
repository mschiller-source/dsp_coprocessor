--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axil_async_1_0
-- Description: Connects an AXI4-Lite master to a slave with another clock. The response comes from the
--              slave, so it still means that the slave has done what was asked. Reads and writes do not
--              wait for each other.
--              A small FIFO for each of: writes, their responses, addresses to read, and what was read.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_axil_1_0.all;

entity axil_async_1_0 is
  port (
    i_clk_master   : in  std_logic;
    i_reset_master : in  std_logic;  -- synchronous, active high. For both see fifo_async.
    i_master       : in  t_axil_to_slave;
    o_master       : out t_axil_from_slave;

    i_clk_slave    : in  std_logic;
    i_reset_slave  : in  std_logic;
    o_slave        : out t_axil_to_slave;
    i_slave        : in  t_axil_from_slave
  );
end entity;

architecture rtl of axil_async_1_0 is

  constant c_depth_log2 : positive := 1;  -- two words, there is no hurry
  constant c_aw         : natural  := 36;  -- the address starts here, behind data and strobe

  signal write          : std_logic_vector(c_aw + c_axil_address_width-1 downto 0);
  signal write_ready    : std_logic;
  signal write_out      : std_logic_vector(write'range);
  signal write_valid    : std_logic;
  signal write_taken    : std_logic;
  signal aw_done        : std_logic := '0';  -- the slave has taken the address, but not the data yet
  signal w_done         : std_logic := '0';

  signal read           : std_logic_vector(33 downto 0);  -- data and response
  signal read_out       : std_logic_vector(33 downto 0);

begin

  ------------------------------------------------------------------------------
  -- Writes: address and data cross together
  ------------------------------------------------------------------------------
  write            <= i_master.awaddr & i_master.wstrb & i_master.wdata;
  o_master.awready <= write_ready and i_master.wvalid;
  o_master.wready  <= write_ready and i_master.awvalid;

  writes : entity dsp_coproc.fifo_async_1_0
    generic map (g_width => write'length, g_depth_log2 => c_depth_log2)
    port map (
      i_clk_in    => i_clk_master,
      i_reset_in  => i_reset_master,
      i_data      => write,
      i_valid     => i_master.awvalid and i_master.wvalid,
      o_ready     => write_ready,
      o_count     => open,
      i_clk_out   => i_clk_slave,
      i_reset_out => i_reset_slave,
      o_data      => write_out,
      o_valid     => write_valid,
      i_ready     => write_taken
    );

  o_slave.awaddr  <= write_out(write'high downto c_aw);
  o_slave.wstrb   <= write_out(35 downto 32);
  o_slave.wdata   <= write_out(31 downto 0);
  o_slave.awvalid <= write_valid and not aw_done;
  o_slave.wvalid  <= write_valid and not w_done;
  write_taken     <= (i_slave.awready or aw_done) and (i_slave.wready or w_done);

  process (i_clk_slave)
  begin
    if rising_edge(i_clk_slave) then
      if write_valid = '1' then
        aw_done <= (i_slave.awready or aw_done) and not write_taken;
        w_done  <= (i_slave.wready or w_done) and not write_taken;
      end if;
      if i_reset_slave = '1' then
        aw_done <= '0';
        w_done  <= '0';
      end if;
    end if;
  end process;

  write_responses : entity dsp_coproc.fifo_async_1_0
    generic map (g_width => 2, g_depth_log2 => c_depth_log2)
    port map (
      i_clk_in    => i_clk_slave,
      i_reset_in  => i_reset_slave,
      i_data      => i_slave.bresp,
      i_valid     => i_slave.bvalid,
      o_ready     => o_slave.bready,
      o_count     => open,
      i_clk_out   => i_clk_master,
      i_reset_out => i_reset_master,
      o_data      => o_master.bresp,
      o_valid     => o_master.bvalid,
      i_ready     => i_master.bready
    );

  ------------------------------------------------------------------------------
  -- Reads
  ------------------------------------------------------------------------------
  reads : entity dsp_coproc.fifo_async_1_0
    generic map (g_width => c_axil_address_width, g_depth_log2 => c_depth_log2)
    port map (
      i_clk_in    => i_clk_master,
      i_reset_in  => i_reset_master,
      i_data      => i_master.araddr,
      i_valid     => i_master.arvalid,
      o_ready     => o_master.arready,
      o_count     => open,
      i_clk_out   => i_clk_slave,
      i_reset_out => i_reset_slave,
      o_data      => o_slave.araddr,
      o_valid     => o_slave.arvalid,
      i_ready     => i_slave.arready
    );

  read           <= i_slave.rresp & i_slave.rdata;
  o_master.rresp <= read_out(33 downto 32);
  o_master.rdata <= read_out(31 downto 0);

  read_responses : entity dsp_coproc.fifo_async_1_0
    generic map (g_width => read'length, g_depth_log2 => c_depth_log2)
    port map (
      i_clk_in    => i_clk_slave,
      i_reset_in  => i_reset_slave,
      i_data      => read,
      i_valid     => i_slave.rvalid,
      o_ready     => o_slave.rready,
      o_count     => open,
      i_clk_out   => i_clk_master,
      i_reset_out => i_reset_master,
      o_data      => read_out,
      o_valid     => o_master.rvalid,
      i_ready     => i_master.rready
    );

end architecture;
