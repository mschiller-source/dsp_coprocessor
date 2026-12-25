--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_write_1_0
-- Description: The write half of the memory port. Takes requests from all channels in turn, one
--              burst each, takes the data of that burst, and tells the channel when it is in memory.
--              All of the data must be there when it is requested, see pkg_axi_sgdma.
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

entity axi_sgdma_write_1_0 is
  generic (
    g_num_requesters   : positive := 1;
    g_outstanding_log2 : positive := 5  -- bursts on their way
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;  -- synchronous, active high

    i_requests    : in  t_memory_request_array(0 to g_num_requesters-1);
    o_accept      : out std_logic_vector(0 to g_num_requesters-1);
    i_data        : in  t_write_data_array(0 to g_num_requesters-1);  -- the next beat
    o_data_taken  : out std_logic_vector(0 to g_num_requesters-1);
    o_written     : out std_logic_vector(0 to g_num_requesters-1);    -- one clock for each burst
    o_error       : out std_logic;                                    -- with o_written

    m_axi_awaddr  : out std_logic_vector(c_address_width-1 downto 0);
    m_axi_awlen   : out std_logic_vector(7 downto 0);
    m_axi_awvalid : out std_logic;
    m_axi_awready : in  std_logic;
    m_axi_wdata   : out t_beat;
    m_axi_wstrb   : out t_strobe;
    m_axi_wlast   : out std_logic;
    m_axi_wvalid  : out std_logic;
    m_axi_wready  : in  std_logic;
    m_axi_bresp   : in  std_logic_vector(1 downto 0);
    m_axi_bvalid  : in  std_logic;
    m_axi_bready  : out std_logic
  );
end entity;

architecture rtl of axi_sgdma_write_1_0 is

  constant c_owner_width : positive := 5;  -- enough for 32 requesters

  signal valid        : std_logic_vector(0 to g_num_requesters-1);
  signal chosen       : natural range 0 to g_num_requesters-1 := 0;
  signal chosen_valid : std_logic := '0';
  signal accept       : std_logic_vector(0 to g_num_requesters-1) := (others => '0');
  signal awvalid      : std_logic := '0';

  signal source       : natural range 0 to g_num_requesters-1 := 0;  -- whose data is sent now
  signal sending      : std_logic := '0';
  signal beats_left   : unsigned(4 downto 0);
  signal last_beat    : std_logic;
  signal data         : t_write_data;
  signal data_ready   : std_logic;

  signal push         : std_logic := '0';
  signal push_owner   : std_logic_vector(c_owner_width-1 downto 0);
  signal owner        : std_logic_vector(c_owner_width-1 downto 0);  -- whose response comes next
  signal owner_valid  : std_logic;
  signal count        : unsigned(g_outstanding_log2 downto 0);
  signal room         : std_logic := '0';

  signal bready       : std_logic := '0';
  signal bvalid       : std_logic := '0';
  signal berror       : std_logic;

begin

  assert g_num_requesters <= 2**c_owner_width report "too many requesters" severity failure;

  o_accept      <= accept;
  m_axi_awvalid <= awvalid;

  gen_valid : for k in 0 to g_num_requesters-1 generate
    valid(k)        <= i_requests(k).valid and not accept(k);
    o_data_taken(k) <= sending and data_ready when source = k else '0';
  end generate;

  data      <= i_data(source);
  last_beat <= '1' when beats_left = 1 else '0';

  ------------------------------------------------------------------------------
  -- Requests: choose while the data of the burst before is still being sent
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      accept <= (others => '0');
      push   <= '0';
      room   <= '1' when count < 2**g_outstanding_log2 - 4 else '0';

      if m_axi_awready = '1' then
        awvalid <= '0';
      end if;
      if sending = '1' and data_ready = '1' then
        beats_left <= beats_left - 1;
        if last_beat = '1' then
          sending <= '0';
        end if;
      end if;

      if chosen_valid = '0' then
        chosen       <= f_next_in_turn(valid, chosen);
        chosen_valid <= or valid;
      elsif room = '1' and awvalid = '0' and (sending = '0' or (last_beat = '1' and data_ready = '1')) then
        -- Not in the clock of m_axi_awready: that would lead to all these registers. It costs no clock when
        -- the memory is ready at once, because the next one is chosen in that clock.
        awvalid        <= '1';
        m_axi_awaddr   <= std_logic_vector(i_requests(chosen).address);
        m_axi_awlen    <= std_logic_vector(resize(i_requests(chosen).beats - 1, 8));
        accept(chosen) <= '1';
        push           <= '1';
        push_owner     <= std_logic_vector(to_unsigned(chosen, c_owner_width));
        source         <= chosen;
        sending        <= '1';
        beats_left     <= i_requests(chosen).beats;
        chosen_valid   <= '0';
      end if;

      if i_reset = '1' then
        accept       <= (others => '0');
        push         <= '0';
        awvalid      <= '0';
        sending      <= '0';
        chosen_valid <= '0';
      end if;
    end if;
  end process;

  data_register : entity dsp_coproc.axis_skidbuffer_1_0
    generic map (g_data_width => c_beat_width, g_user_width => c_beat_bytes)
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      s_axis_tdata  => data.data,
      s_axis_tuser  => data.strobe,
      s_axis_tlast  => last_beat,
      s_axis_tvalid => sending,
      s_axis_tready => data_ready,
      m_axis_tdata  => m_axi_wdata,
      m_axis_tuser  => m_axi_wstrb,
      m_axis_tlast  => m_axi_wlast,
      m_axis_tvalid => m_axi_wvalid,
      m_axis_tready => m_axi_wready
    );

  ------------------------------------------------------------------------------
  -- Responses
  ------------------------------------------------------------------------------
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
      i_ready => bvalid,
      o_count => count
    );

  -- The owner is known in time: the response comes after the last data
  m_axi_bready <= bready;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      bready  <= not i_reset;
      bvalid  <= m_axi_bvalid and bready;
      berror  <= m_axi_bresp(1);

      o_error <= berror;
      for k in 0 to g_num_requesters-1 loop
        o_written(k) <= '1' when bvalid = '1' and owner_valid = '1' and i_reset = '0'
                        and unsigned(owner) = k else '0';
      end loop;
    end if;
  end process;

end architecture;
