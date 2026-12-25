--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_read_1_0
-- Description: The read half of the memory port. Takes requests from all parts of the DMA in turn,
--              one burst each, and gives each its data. Many bursts can be on their way at a time;
--              their data comes back in the order of the requests. Data is never held up here.
--
-- The processor's port takes a part of the clock, so every output comes from a register, and an input
-- goes to a register with at most one level of logic before it.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_axi_sgdma_1_0.all;

entity axi_sgdma_read_1_0 is
  generic (
    g_num_requesters   : positive := 3;
    g_outstanding_log2 : positive := 5  -- bursts on their way
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;  -- synchronous, active high

    i_requests    : in  t_memory_request_array(0 to g_num_requesters-1);
    o_accept      : out std_logic_vector(0 to g_num_requesters-1);
    o_data        : out t_read_data;
    o_data_valid  : out std_logic_vector(0 to g_num_requesters-1);

    m_axi_araddr  : out std_logic_vector(c_address_width-1 downto 0);
    m_axi_arlen   : out std_logic_vector(7 downto 0);
    m_axi_arvalid : out std_logic;
    m_axi_arready : in  std_logic;
    m_axi_rdata   : in  t_beat;
    m_axi_rresp   : in  std_logic_vector(1 downto 0);
    m_axi_rlast   : in  std_logic;
    m_axi_rvalid  : in  std_logic;
    m_axi_rready  : out std_logic
  );
end entity;

architecture rtl of axi_sgdma_read_1_0 is

  constant c_owner_width : positive := 5;  -- enough for 32 requesters

  signal valid        : std_logic_vector(0 to g_num_requesters-1);
  signal chosen       : natural range 0 to g_num_requesters-1 := 0;
  signal chosen_valid : std_logic := '0';
  signal accept       : std_logic_vector(0 to g_num_requesters-1) := (others => '0');
  signal arvalid      : std_logic := '0';

  signal push         : std_logic := '0';
  signal push_owner   : std_logic_vector(c_owner_width-1 downto 0);
  signal owner        : std_logic_vector(c_owner_width-1 downto 0);  -- whose burst comes next
  signal owner_valid  : std_logic;
  signal owner_done   : std_logic;
  signal count        : unsigned(g_outstanding_log2 downto 0);
  signal room         : std_logic := '0';

  signal rready       : std_logic := '0';
  signal rvalid       : std_logic := '0';
  signal rdata        : t_read_data;

begin

  assert g_num_requesters <= 2**c_owner_width report "too many requesters" severity failure;

  o_accept      <= accept;
  m_axi_arvalid <= arvalid;

  gen_valid : for k in 0 to g_num_requesters-1 generate
    valid(k) <= i_requests(k).valid and not accept(k);
  end generate;

  ------------------------------------------------------------------------------
  -- Requests: choose in one clock, send in the next
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      accept <= (others => '0');
      push   <= '0';
      room   <= '1' when count < 2**g_outstanding_log2 - 4 else '0';

      if m_axi_arready = '1' then
        arvalid <= '0';
      end if;

      if chosen_valid = '0' then
        chosen       <= f_next_in_turn(valid, chosen);
        chosen_valid <= or valid;
      elsif room = '1' and arvalid = '0' then
        -- Not in the clock of m_axi_arready: that would lead to all these registers. It costs no clock when
        -- the memory is ready at once, because the next one is chosen in that clock.
        arvalid        <= '1';
        m_axi_araddr   <= std_logic_vector(i_requests(chosen).address);
        m_axi_arlen    <= std_logic_vector(resize(i_requests(chosen).beats - 1, 8));
        accept(chosen) <= '1';
        push           <= '1';
        push_owner     <= std_logic_vector(to_unsigned(chosen, c_owner_width));
        chosen_valid   <= '0';
      end if;

      if i_reset = '1' then
        accept       <= (others => '0');
        push         <= '0';
        arvalid      <= '0';
        chosen_valid <= '0';
      end if;
    end if;
  end process;

  owners : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => c_owner_width, g_depth_log2 => g_outstanding_log2, g_ram_style => "distributed")
    port map (
      i_clk   => i_clk,
      i_reset => i_reset,
      i_data  => push_owner,
      i_valid => push,
      o_ready => open,
      o_data  => owner,
      o_valid => owner_valid,
      i_ready => owner_done,
      o_count => count
    );

  ------------------------------------------------------------------------------
  -- Data
  ------------------------------------------------------------------------------
  -- There is always room for it. The owner is known in time: data comes at the earliest one clock after
  -- its address was taken, and is looked at another clock later.
  m_axi_rready <= rready;
  owner_done   <= rvalid and rdata.last;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      rready <= not i_reset;
      rvalid <= m_axi_rvalid and rready;
      rdata  <= (data => m_axi_rdata, last => m_axi_rlast, error => m_axi_rresp(1));

      o_data <= rdata;
      for k in 0 to g_num_requesters-1 loop
        o_data_valid(k) <= '1' when rvalid = '1' and owner_valid = '1' and i_reset = '0'
                           and unsigned(owner) = k else '0';
      end loop;
    end if;
  end process;

end architecture;
