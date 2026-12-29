--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   sync_handshake_cocotb_1_0
-- Description: Simulation only. A handshake in each direction with the resets of sync_reset, for
--              dsp_coproc_python/cocotb_sync_handshake_resets_1_0.py
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;

entity sync_handshake_cocotb_1_0 is
  generic (
    g_width     : positive := 32
  );
  port (
    i_clk_a     : in  std_logic;
    i_reset_a   : in  std_logic;
    o_reset_a   : out std_logic;
    -- From a to b, here the end in a
    i_ab_data   : in  std_logic_vector(g_width-1 downto 0);
    i_ab_valid  : in  std_logic;
    o_ab_ready  : out std_logic;
    -- From b to a, here the end in a
    o_ba_data   : out std_logic_vector(g_width-1 downto 0);
    o_ba_valid  : out std_logic;

    i_clk_b     : in  std_logic;
    i_reset_b   : in  std_logic;
    o_reset_b   : out std_logic;
    o_ab_data   : out std_logic_vector(g_width-1 downto 0);
    o_ab_valid  : out std_logic;
    i_ba_data   : in  std_logic_vector(g_width-1 downto 0);
    i_ba_valid  : in  std_logic;
    o_ba_ready  : out std_logic
  );
end entity;

architecture sim of sync_handshake_cocotb_1_0 is

  signal reset_a : std_logic;
  signal reset_b : std_logic;

begin

  o_reset_a <= reset_a;
  o_reset_b <= reset_b;

  resets : entity dsp_coproc.sync_reset_1_0
    port map (
      i_clk_a   => i_clk_a,
      i_reset_a => i_reset_a,
      o_reset_a => reset_a,
      i_clk_b   => i_clk_b,
      i_reset_b => i_reset_b,
      o_reset_b => reset_b
    );

  a_to_b : entity dsp_coproc.sync_handshake_1_0
    generic map (g_width => g_width)
    port map (
      i_clk_in    => i_clk_a,
      i_reset_in  => reset_a,
      i_data      => i_ab_data,
      i_valid     => i_ab_valid,
      o_ready     => o_ab_ready,
      i_clk_out   => i_clk_b,
      i_reset_out => reset_b,
      o_data      => o_ab_data,
      o_valid     => o_ab_valid
    );

  b_to_a : entity dsp_coproc.sync_handshake_1_0
    generic map (g_width => g_width)
    port map (
      i_clk_in    => i_clk_b,
      i_reset_in  => reset_b,
      i_data      => i_ba_data,
      i_valid     => i_ba_valid,
      o_ready     => o_ba_ready,
      i_clk_out   => i_clk_a,
      i_reset_out => reset_a,
      o_data      => o_ba_data,
      o_valid     => o_ba_valid
    );

end architecture;
