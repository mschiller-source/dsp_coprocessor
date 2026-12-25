--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_axil_1_0
-- Description: AXI4-Lite with 32-bit data as records, so that there can be arrays of it
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

package pkg_axil_1_0 is

  constant c_axil_address_width : natural := 16;

  type t_axil_to_slave is record
    awaddr  : std_logic_vector(c_axil_address_width-1 downto 0);
    awvalid : std_logic;
    wdata   : std_logic_vector(31 downto 0);
    wstrb   : std_logic_vector(3 downto 0);
    wvalid  : std_logic;
    bready  : std_logic;
    araddr  : std_logic_vector(c_axil_address_width-1 downto 0);
    arvalid : std_logic;
    rready  : std_logic;
  end record;
  type t_axil_to_slave_array is array (natural range <>) of t_axil_to_slave;

  type t_axil_from_slave is record
    awready : std_logic;
    wready  : std_logic;
    bresp   : std_logic_vector(1 downto 0);
    bvalid  : std_logic;
    arready : std_logic;
    rdata   : std_logic_vector(31 downto 0);
    rresp   : std_logic_vector(1 downto 0);
    rvalid  : std_logic;
  end record;
  type t_axil_from_slave_array is array (natural range <>) of t_axil_from_slave;

  -- For g_windows of axil_decoder: all windows that no other slave has
  constant c_axil_others : integer := -1;

  constant c_axil_okay   : std_logic_vector(1 downto 0) := "00";
  constant c_axil_decerr : std_logic_vector(1 downto 0) := "11";  -- there is nothing at this address

end package;
