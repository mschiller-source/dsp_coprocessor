--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axil_decoder_1_0
-- Description: Connects one AXI4-Lite master to several slaves, by address. The address space is
--              divided into windows of 2**g_window_log2 bytes; g_windows gives the window of each
--              slave, and c_axil_others those that no other one has. Without such a slave an access to
--              any other window is answered with DECERR.
--              One write and one read at a time, meant for registers.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_axil_1_0.all;

entity axil_decoder_1_0 is
  generic (
    g_windows     : integer_vector;  -- one for each slave
    g_window_log2 : positive := 6
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;  -- synchronous, active high

    i_master      : in  t_axil_to_slave;
    o_master      : out t_axil_from_slave;
    o_slaves      : out t_axil_to_slave_array(0 to g_windows'length-1);
    i_slaves      : in  t_axil_from_slave_array(0 to g_windows'length-1)
  );
end entity;

architecture rtl of axil_decoder_1_0 is

  constant c_num_slaves : positive := g_windows'length;
  subtype  t_slave is natural range 0 to c_num_slaves-1;

  -- s_select: the address is there, find the slave. s_slave: the slave takes the request and answers.
  type t_state is (s_idle, s_select, s_slave, s_answer);
  signal wr_state   : t_state := s_idle;
  signal rd_state   : t_state := s_idle;

  signal awaddr     : std_logic_vector(c_axil_address_width-1 downto 0);
  signal wdata      : std_logic_vector(31 downto 0);
  signal wstrb      : std_logic_vector(3 downto 0);
  signal wr_slave   : t_slave := 0;
  signal awvalid    : std_logic := '0';
  signal wvalid     : std_logic := '0';
  signal have_aw    : std_logic := '0';
  signal have_w     : std_logic := '0';
  signal bvalid     : std_logic := '0';

  signal araddr     : std_logic_vector(c_axil_address_width-1 downto 0);
  signal rd_slave   : t_slave := 0;
  signal arvalid    : std_logic := '0';
  signal rvalid     : std_logic := '0';

  signal wr_select  : std_logic_vector(0 to c_num_slaves-1);
  signal rd_select  : std_logic_vector(0 to c_num_slaves-1);

  procedure p_find(address : in std_logic_vector; signal slave : out t_slave; found : out boolean) is
    variable window : natural;
  begin
    window := to_integer(unsigned(address(c_axil_address_width-1 downto g_window_log2)));
    slave  <= 0;
    found  := false;
    for k in 0 to c_num_slaves-1 loop
      if g_windows(g_windows'low + k) = c_axil_others then
        slave <= k;
        found := true;
      end if;
    end loop;
    for k in 0 to c_num_slaves-1 loop
      if g_windows(g_windows'low + k) = window then
        slave <= k;
        found := true;
      end if;
    end loop;
  end procedure;

begin

  gen_slaves : for k in 0 to c_num_slaves-1 generate
    wr_select(k) <= '1' when wr_slave = k else '0';
    rd_select(k) <= '1' when rd_slave = k else '0';
    o_slaves(k) <= (awaddr  => awaddr,
                    awvalid => awvalid and wr_select(k),
                    wdata   => wdata,
                    wstrb   => wstrb,
                    wvalid  => wvalid and wr_select(k),
                    bready  => '1',
                    araddr  => araddr,
                    arvalid => arvalid and rd_select(k),
                    rready  => '1');
  end generate;

  -- Not in reset: the reset can go on after the master is out of its own, and what is taken then is lost
  o_master.awready <= '1' when wr_state = s_idle and have_aw = '0' and i_reset = '0' else '0';
  o_master.wready  <= '1' when wr_state = s_idle and have_w = '0' and i_reset = '0' else '0';
  o_master.bvalid  <= bvalid;
  o_master.arready <= '1' when rd_state = s_idle and i_reset = '0' else '0';
  o_master.rvalid  <= rvalid;

  process (i_clk)
    variable found : boolean;
  begin
    if rising_edge(i_clk) then
      case wr_state is
        when s_idle =>
          -- Address and data can come in any order
          if i_master.awvalid = '1' and have_aw = '0' then
            awaddr  <= i_master.awaddr;
            have_aw <= '1';
          end if;
          if i_master.wvalid = '1' and have_w = '0' then
            wdata   <= i_master.wdata;
            wstrb   <= i_master.wstrb;
            have_w  <= '1';
          end if;
          if have_aw = '1' and have_w = '1' then
            wr_state <= s_select;
          end if;

        when s_select =>
          p_find(awaddr, wr_slave, found);
          have_aw <= '0';
          have_w  <= '0';
          if found then
            awvalid  <= '1';
            wvalid   <= '1';
            wr_state <= s_slave;
          else
            o_master.bresp <= c_axil_decerr;
            bvalid         <= '1';
            wr_state       <= s_answer;
          end if;

        when s_slave =>
          if i_slaves(wr_slave).awready = '1' then
            awvalid <= '0';
          end if;
          if i_slaves(wr_slave).wready = '1' then
            wvalid <= '0';
          end if;
          if i_slaves(wr_slave).bvalid = '1' then
            o_master.bresp <= i_slaves(wr_slave).bresp;
            bvalid         <= '1';
            wr_state       <= s_answer;
          end if;

        when s_answer =>
          if i_master.bready = '1' then
            bvalid   <= '0';
            wr_state <= s_idle;
          end if;
      end case;

      case rd_state is
        when s_idle =>
          if i_master.arvalid = '1' then
            araddr   <= i_master.araddr;
            rd_state <= s_select;
          end if;

        when s_select =>
          p_find(araddr, rd_slave, found);
          if found then
            arvalid  <= '1';
            rd_state <= s_slave;
          else
            o_master.rdata <= (others => '0');
            o_master.rresp <= c_axil_decerr;
            rvalid         <= '1';
            rd_state       <= s_answer;
          end if;

        when s_slave =>
          if i_slaves(rd_slave).arready = '1' then
            arvalid <= '0';
          end if;
          if i_slaves(rd_slave).rvalid = '1' then
            o_master.rdata <= i_slaves(rd_slave).rdata;
            o_master.rresp <= i_slaves(rd_slave).rresp;
            rvalid         <= '1';
            rd_state       <= s_answer;
          end if;

        when s_answer =>
          if i_master.rready = '1' then
            rvalid   <= '0';
            rd_state <= s_idle;
          end if;
      end case;

      if i_reset = '1' then
        wr_state <= s_idle;
        rd_state <= s_idle;
        have_aw  <= '0';
        have_w   <= '0';
        awvalid  <= '0';
        wvalid   <= '0';
        bvalid   <= '0';
        arvalid  <= '0';
        rvalid   <= '0';
      end if;
    end if;
  end process;

end architecture;
