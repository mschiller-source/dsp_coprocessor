--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axil_decoder_cocotb_1_0
-- Description: Simulation only. The decoder with three slaves, and ports without records, for
--              dsp_coproc_python/cocotb_axil_decoder_1_0.py, which has the same list of windows.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;
use dsp_coproc.pkg_axil_1_0.all;

entity axil_decoder_cocotb_1_0 is
  generic (
    g_others        : boolean  := false;  -- the slave in the middle gets all other windows, and not window 5
    g_window_log2   : positive := 6
  );
  port (
    i_clk           : in  std_logic;
    i_reset         : in  std_logic;

    s_axil_awaddr   : in  std_logic_vector(15 downto 0);
    s_axil_awvalid  : in  std_logic;
    s_axil_awready  : out std_logic;
    s_axil_wdata    : in  std_logic_vector(31 downto 0);
    s_axil_wstrb    : in  std_logic_vector(3 downto 0);
    s_axil_wvalid   : in  std_logic;
    s_axil_wready   : out std_logic;
    s_axil_bresp    : out std_logic_vector(1 downto 0);
    s_axil_bvalid   : out std_logic;
    s_axil_bready   : in  std_logic;
    s_axil_araddr   : in  std_logic_vector(15 downto 0);
    s_axil_arvalid  : in  std_logic;
    s_axil_arready  : out std_logic;
    s_axil_rdata    : out std_logic_vector(31 downto 0);
    s_axil_rresp    : out std_logic_vector(1 downto 0);
    s_axil_rvalid   : out std_logic;
    s_axil_rready   : in  std_logic;

    m0_axil_awaddr  : out std_logic_vector(15 downto 0);
    m0_axil_awvalid : out std_logic;
    m0_axil_awready : in  std_logic;
    m0_axil_wdata   : out std_logic_vector(31 downto 0);
    m0_axil_wstrb   : out std_logic_vector(3 downto 0);
    m0_axil_wvalid  : out std_logic;
    m0_axil_wready  : in  std_logic;
    m0_axil_bresp   : in  std_logic_vector(1 downto 0);
    m0_axil_bvalid  : in  std_logic;
    m0_axil_bready  : out std_logic;
    m0_axil_araddr  : out std_logic_vector(15 downto 0);
    m0_axil_arvalid : out std_logic;
    m0_axil_arready : in  std_logic;
    m0_axil_rdata   : in  std_logic_vector(31 downto 0);
    m0_axil_rresp   : in  std_logic_vector(1 downto 0);
    m0_axil_rvalid  : in  std_logic;
    m0_axil_rready  : out std_logic;

    m1_axil_awaddr  : out std_logic_vector(15 downto 0);
    m1_axil_awvalid : out std_logic;
    m1_axil_awready : in  std_logic;
    m1_axil_wdata   : out std_logic_vector(31 downto 0);
    m1_axil_wstrb   : out std_logic_vector(3 downto 0);
    m1_axil_wvalid  : out std_logic;
    m1_axil_wready  : in  std_logic;
    m1_axil_bresp   : in  std_logic_vector(1 downto 0);
    m1_axil_bvalid  : in  std_logic;
    m1_axil_bready  : out std_logic;
    m1_axil_araddr  : out std_logic_vector(15 downto 0);
    m1_axil_arvalid : out std_logic;
    m1_axil_arready : in  std_logic;
    m1_axil_rdata   : in  std_logic_vector(31 downto 0);
    m1_axil_rresp   : in  std_logic_vector(1 downto 0);
    m1_axil_rvalid  : in  std_logic;
    m1_axil_rready  : out std_logic;

    m2_axil_awaddr  : out std_logic_vector(15 downto 0);
    m2_axil_awvalid : out std_logic;
    m2_axil_awready : in  std_logic;
    m2_axil_wdata   : out std_logic_vector(31 downto 0);
    m2_axil_wstrb   : out std_logic_vector(3 downto 0);
    m2_axil_wvalid  : out std_logic;
    m2_axil_wready  : in  std_logic;
    m2_axil_bresp   : in  std_logic_vector(1 downto 0);
    m2_axil_bvalid  : in  std_logic;
    m2_axil_bready  : out std_logic;
    m2_axil_araddr  : out std_logic_vector(15 downto 0);
    m2_axil_arvalid : out std_logic;
    m2_axil_arready : in  std_logic;
    m2_axil_rdata   : in  std_logic_vector(31 downto 0);
    m2_axil_rresp   : in  std_logic_vector(1 downto 0);
    m2_axil_rvalid  : in  std_logic;
    m2_axil_rready  : out std_logic
  );
end entity;

architecture sim of axil_decoder_cocotb_1_0 is

  function f_window_1 return integer is
  begin
    if g_others then
      return c_axil_others;
    else
      return 5;
    end if;
  end function;

  -- An answer is only there while it is valid. A slave may change it after that, and the decoder has to store it.
  function f_valid(bits : std_logic_vector; valid : std_logic) return std_logic_vector is
    constant c_unknown : std_logic_vector(bits'range) := (others => 'X');
  begin
    if valid = '1' then
      return bits;
    end if;
    return c_unknown;
  end function;

  signal from_master : t_axil_to_slave;
  signal to_master   : t_axil_from_slave;
  signal to_slaves   : t_axil_to_slave_array(0 to 2);
  signal from_slaves : t_axil_from_slave_array(0 to 2);

begin

  from_master <= (s_axil_awaddr, s_axil_awvalid, s_axil_wdata, s_axil_wstrb, s_axil_wvalid, s_axil_bready,
                  s_axil_araddr, s_axil_arvalid, s_axil_rready);
  (s_axil_awready, s_axil_wready, s_axil_bresp, s_axil_bvalid,
   s_axil_arready, s_axil_rdata, s_axil_rresp, s_axil_rvalid) <= to_master;

  dut : entity dsp_coproc.axil_decoder_1_0
    generic map (
      g_windows     => (0, f_window_1, 2**(c_axil_address_width - g_window_log2) - 1),
      g_window_log2 => g_window_log2
    )
    port map (
      i_clk    => i_clk,
      i_reset  => i_reset,
      i_master => from_master,
      o_master => to_master,
      o_slaves => to_slaves,
      i_slaves => from_slaves
    );

  (m0_axil_awaddr, m0_axil_awvalid, m0_axil_wdata, m0_axil_wstrb, m0_axil_wvalid, m0_axil_bready,
   m0_axil_araddr, m0_axil_arvalid, m0_axil_rready) <= to_slaves(0);
  from_slaves(0) <= (m0_axil_awready, m0_axil_wready, f_valid(m0_axil_bresp, m0_axil_bvalid), m0_axil_bvalid,
                     m0_axil_arready, f_valid(m0_axil_rdata, m0_axil_rvalid), f_valid(m0_axil_rresp, m0_axil_rvalid), m0_axil_rvalid);

  (m1_axil_awaddr, m1_axil_awvalid, m1_axil_wdata, m1_axil_wstrb, m1_axil_wvalid, m1_axil_bready,
   m1_axil_araddr, m1_axil_arvalid, m1_axil_rready) <= to_slaves(1);
  from_slaves(1) <= (m1_axil_awready, m1_axil_wready, f_valid(m1_axil_bresp, m1_axil_bvalid), m1_axil_bvalid,
                     m1_axil_arready, f_valid(m1_axil_rdata, m1_axil_rvalid), f_valid(m1_axil_rresp, m1_axil_rvalid), m1_axil_rvalid);

  (m2_axil_awaddr, m2_axil_awvalid, m2_axil_wdata, m2_axil_wstrb, m2_axil_wvalid, m2_axil_bready,
   m2_axil_araddr, m2_axil_arvalid, m2_axil_rready) <= to_slaves(2);
  from_slaves(2) <= (m2_axil_awready, m2_axil_wready, f_valid(m2_axil_bresp, m2_axil_bvalid), m2_axil_bvalid,
                     m2_axil_arready, f_valid(m2_axil_rdata, m2_axil_rvalid), f_valid(m2_axil_rresp, m2_axil_rvalid), m2_axil_rvalid);

end architecture;
