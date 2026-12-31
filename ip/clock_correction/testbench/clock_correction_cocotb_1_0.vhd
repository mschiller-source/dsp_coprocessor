--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   clock_correction_cocotb_1_0
-- Description: Simulation only. clock_correction next to channelizer_registers, which it replaces, for
--              dsp_coproc_python/cocotb_clock_correction_old_1_0.py. The old one has inputs of its own, as its path starts at another clock.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

library dsp_coproc;

entity clock_correction_cocotb_1_0 is
  generic (
    g_block             : positive := 64;
    g_power_saving      : boolean  := true
  );
  port (
    i_radio_clk         : in  std_logic;
    i_radio_reset       : in  std_logic;
    i_dsp_clk           : in  std_logic;

    i_write             : in  std_logic;
    i_write_address     : in  std_logic_vector(7 downto 0);
    i_write_data        : in  std_logic_vector(31 downto 0);
    i_read_address      : in  std_logic_vector(7 downto 0);
    o_read_data         : out std_logic_vector(63 downto 0);
    i_sample            : in  std_logic_vector(31 downto 0);
    i_time              : in  std_logic_vector(63 downto 0);
    i_pps               : in  std_logic;
    i_run               : in  std_logic;
    o_on                : out std_logic;
    o_power_saving      : out std_logic;
    o_valid             : out std_logic;
    o_sample            : out std_logic_vector(31 downto 0);
    o_time              : out std_logic_vector(63 downto 0);

    i_old_write         : in  std_logic;
    i_old_write_address : in  std_logic_vector(7 downto 0);
    i_old_write_data    : in  std_logic_vector(31 downto 0);
    o_old_read_data     : out std_logic_vector(63 downto 0);
    i_old_sample        : in  std_logic_vector(31 downto 0);
    i_old_run           : in  std_logic;
    o_old_on            : out std_logic;
    o_old_valid         : out std_logic;
    o_old_sample        : out std_logic_vector(31 downto 0)
  );
end entity;

architecture sim of clock_correction_cocotb_1_0 is

begin

  correction : entity dsp_coproc.clock_correction_1_0
    generic map (g_block => g_block, g_power_saving => g_power_saving)
    port map (
      i_radio_clk     => i_radio_clk,
      i_radio_reset   => i_radio_reset,
      i_dsp_clk       => i_dsp_clk,
      i_write         => i_write,
      i_write_address => i_write_address,
      i_write_data    => i_write_data,
      i_read_address  => i_read_address,
      o_read_data     => o_read_data,
      i_sample        => i_sample,
      i_time          => i_time,
      i_pps           => i_pps,
      i_run           => i_run,
      o_on            => o_on,
      o_power_saving  => o_power_saving,
      o_valid         => o_valid,
      o_sample        => o_sample,
      o_time          => o_time
    );

  old : entity dsp_coproc.channelizer_registers_1_0
    generic map (g_block => g_block)
    port map (
      i_clk           => i_radio_clk,
      i_reset         => i_radio_reset,
      i_write         => i_old_write,
      i_write_address => i_old_write_address,
      i_write_data    => i_old_write_data,
      i_read_address  => i_read_address,
      o_read_data     => o_old_read_data,
      i_sample        => i_old_sample,
      i_run           => i_old_run,
      o_on            => o_old_on,
      o_valid         => o_old_valid,
      o_sample        => o_old_sample
    );

end architecture;
