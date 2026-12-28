--------------------------------------------------------------------------------
-- DSP Coprocessor
--------------------------------------------------------------------------------
--
-- Unit name:   pkt_cfar_1_0
-- Description: Block with a CFAR detector: finds samples that stand out from the noise around them.
--              The noise is the mean power of up to 256 samples before and 256 after the one under
--              test, with up to 8 guard samples between them on each side. What comes out are not
--              samples but words, see cfar_core: 2 for each detection, and 2 at the end of the packet
--              with the number of detections.
--
-- Settings:
--   0  gain word, see pkt_shell. Only the input shift is used.
--   1  15:0 averaging cells before, 31:16 after, 39:32 guard cells before, 47:40 after,
--      63:48 fewest averaging cells for a test
--   2  15:0 threshold, 31:16 smallest magnitude, both in 1/256 dB
--   3  15:0 distance, 31:16 longest group, 32 chain, see cfar_group
-- A packet with values that are not possible, or with other bits of words 1 to 3 that are not 0, is refused.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;
use dsp_coproc.pkg_pkt_shell_1_0.all;

entity pkt_cfar_1_0 is
  generic (
    g_block_id  : natural range 0 to 255
  );
  port (
    i_clk       : in  std_logic;
    i_reset     : in  std_logic;  -- synchronous, active high
    i_in        : in  t_stream;
    o_in_ready  : out std_logic;
    o_out       : out t_stream;
    i_out_ready : in  std_logic
  );
end entity;

architecture rtl of pkt_cfar_1_0 is

  constant c_max_cells   : positive := 256;
  constant c_max_guard   : positive := 8;

  signal settings        : t_word_array(0 to 3);
  signal settings_ok     : std_logic;
  signal cells           : unsigned(9 downto 0);
  signal limits_ok       : std_logic;  -- of the settings that do not depend on each other
  signal cells_ok        : std_logic;
  signal cells_before    : unsigned(8 downto 0);
  signal cells_after     : unsigned(8 downto 0);
  signal guard_before    : unsigned(3 downto 0);
  signal guard_after     : unsigned(3 downto 0);
  signal fewest          : unsigned(9 downto 0);

  signal start           : std_logic;
  signal valid           : std_logic;
  signal last            : std_logic;
  signal in_i            : signed(c_data_width-1 downto 0);
  signal in_q            : signed(c_data_width-1 downto 0);
  signal ready           : std_logic;
  signal room            : std_logic;
  signal result_valid    : std_logic;
  signal result_last     : std_logic;
  signal result          : t_word;

begin

  cells_before <= unsigned(settings(1)(8 downto 0));
  cells_after  <= unsigned(settings(1)(24 downto 16));
  guard_before <= unsigned(settings(1)(35 downto 32));
  guard_after  <= unsigned(settings(1)(43 downto 40));
  fewest       <= unsigned(settings(1)(57 downto 48));

  -- In two steps. The answer is there together with the last word of the settings, two words later.
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      cells     <= resize(cells_before, 10) + cells_after;
      limits_ok <= '1' when unsigned(settings(1)(15 downto 0)) <= c_max_cells and unsigned(settings(1)(31 downto 16)) <= c_max_cells
                   and unsigned(settings(1)(39 downto 32)) <= c_max_guard and unsigned(settings(1)(47 downto 40)) <= c_max_guard
                   and unsigned(settings(1)(63 downto 48)) >= 1 else '0';
      cells_ok  <= '1' when limits_ok = '1' and unsigned(settings(1)(63 downto 48)) <= cells else '0';
    end if;
  end process;
  settings_ok <= '1' when cells_ok = '1'
                      and unsigned(settings(2)(63 downto 32)) = 0
                      and unsigned(settings(3)(63 downto 33)) = 0 else '0';

  shell : entity dsp_coproc.pkt_shell_1_0
    generic map (
      g_block_id       => g_block_id,
      g_settings_words => 4,
      g_buffered       => true,
      g_core_latency   => 40,  -- results that can still come when there is no more room
      g_word_results   => true
    )
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      i_in_1        => i_in,
      o_in_1_ready  => o_in_ready,
      o_in_2_ready  => open,
      o_out_1       => o_out,
      i_out_1_ready => i_out_ready,
      o_out_2       => open,
      o_settings    => settings,
      i_settings_ok => settings_ok,
      o_active      => open,
      o_start       => start,
      o_valid       => valid,
      o_last        => last,
      o_first_i     => in_i,
      o_first_q     => in_q,
      o_second_i    => open,
      o_second_q    => open,
      i_ready       => ready,
      o_room        => room,
      i_valid       => result_valid,
      i_last        => result_last,
      i_word        => result
    );

  core : entity dsp_coproc.cfar_core_1_0
    port map (
      i_clk          => i_clk,
      i_reset        => i_reset,
      i_cells_before => cells_before,
      i_cells_after  => cells_after,
      i_guard_before => guard_before,
      i_guard_after  => guard_after,
      i_fewest       => fewest,
      i_alpha        => unsigned(settings(2)(15 downto 0)),
      i_smallest     => unsigned(settings(2)(31 downto 16)),
      i_distance     => unsigned(settings(3)(15 downto 0)),
      i_chain        => settings(3)(32),
      i_longest      => unsigned(settings(3)(31 downto 16)),
      i_start        => start,
      i_valid        => valid,
      i_last         => last,
      i_i            => in_i,
      i_q            => in_q,
      o_ready        => ready,
      i_room         => room,
      o_valid        => result_valid,
      o_last         => result_last,
      o_word         => result
    );

end architecture;
