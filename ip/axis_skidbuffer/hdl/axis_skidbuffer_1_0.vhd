--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axis_skidbuffer_1_0
-- Description: Registers every signal of an AXI stream in both directions, TREADY included, and
--              still passes one beat per clock. Cuts long paths between blocks and in the router.
--              One clock of latency, holds up to two beats.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity axis_skidbuffer_1_0 is
  generic (
    g_data_width  : positive := 64;
    g_user_width  : positive := 3
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;  -- synchronous, active high

    s_axis_tdata  : in  std_logic_vector(g_data_width-1 downto 0);
    s_axis_tuser  : in  std_logic_vector(g_user_width-1 downto 0);
    s_axis_tlast  : in  std_logic;
    s_axis_tvalid : in  std_logic;
    s_axis_tready : out std_logic;

    m_axis_tdata  : out std_logic_vector(g_data_width-1 downto 0);
    m_axis_tuser  : out std_logic_vector(g_user_width-1 downto 0);
    m_axis_tlast  : out std_logic;
    m_axis_tvalid : out std_logic;
    m_axis_tready : in  std_logic
  );
end entity;

architecture rtl of axis_skidbuffer_1_0 is

  type t_beat is record
    data : std_logic_vector(g_data_width-1 downto 0);
    user : std_logic_vector(g_user_width-1 downto 0);
    last : std_logic;
  end record;

  signal input      : t_beat;
  signal output     : t_beat;             -- what the output shows
  signal skid       : t_beat;             -- the beat that came in while the output was stalled
  signal ready      : std_logic := '0';
  signal skid_valid : std_logic := '0';
  signal out_valid  : std_logic := '0';

begin

  input         <= (data => s_axis_tdata, user => s_axis_tuser, last => s_axis_tlast);
  s_axis_tready <= ready;
  m_axis_tdata  <= output.data;
  m_axis_tuser  <= output.user;
  m_axis_tlast  <= output.last;
  m_axis_tvalid <= out_valid;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if ready = '1' then
        skid <= input;
      end if;

      -- ready and skid_valid are never both high, so a beat is never lost
      if m_axis_tready = '1' or out_valid = '0' then
        -- The output is free: the waiting beat goes first
        if skid_valid = '1' then
          output    <= skid;
          out_valid <= '1';
        else
          output    <= input;
          out_valid <= s_axis_tvalid and ready;
        end if;
        skid_valid <= '0';
        ready      <= '1';
      elsif s_axis_tvalid = '1' and ready = '1' then
        skid_valid <= '1';
        ready      <= '0';
      end if;

      if i_reset = '1' then
        ready      <= '0';
        skid_valid <= '0';
        out_valid  <= '0';
      end if;
    end if;
  end process;

end architecture;
