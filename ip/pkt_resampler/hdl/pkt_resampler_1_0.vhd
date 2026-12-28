--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_resampler_1_0
-- Description: Block with an arbitrary resampler: it lowers the sample rate by any factor up to just below 256, or raises it by
--              any factor up to 2.
--
-- Settings:
--   0  gain word, see pkt_shell
--   1  step: input samples for each output sample, times 2**56. At least 1/2.
--   2  start, times 2**56: the first result is at the position 17 + start in the packet, where 0 is the first sample.
--   3  results: the packet gets exactly this many, and what comes behind them is dropped. With fewer it gets the error flag.
--      0: all there are. At most 2**32 - 1.
--
-- It only interpolates. What would alias at the output rate has to be gone before, for example with pkt_fir. Its
-- error is 77 dB down for signals up to 0.4 of the input rate, and 85 dB up to 1/3 of it.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;
use dsp_coproc.pkg_resampler_1_0.all;

entity pkt_resampler_1_0 is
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

architecture rtl of pkt_resampler_1_0 is

  constant c_core_latency : positive := c_half_band_latency + c_farrow_latency + 2;

  signal settings         : t_word_array(0 to 3);
  signal settings_ok      : std_logic;
  signal start            : std_logic;
  signal ready            : std_logic;
  signal room             : std_logic;
  signal valid            : std_logic;
  signal last             : std_logic;
  signal in_i             : signed(c_sample_width-1 downto 0);
  signal in_q             : signed(c_sample_width-1 downto 0);
  signal result_valid     : std_logic;
  signal result_last      : std_logic;
  signal result_error     : std_logic;
  signal result_i         : signed(c_inner_width-1 downto 0);
  signal result_q         : signed(c_inner_width-1 downto 0);

begin

  settings_ok <= (or settings(1)(63 downto c_fraction_bits-1)) and not (or settings(3)(63 downto 32));

  shell : entity dsp_coproc.pkt_shell_1_0
    generic map (
      g_block_id        => g_block_id,
      g_settings_words  => 4,
      g_buffered        => true,
      g_core_latency    => c_core_latency,
      g_first_width     => c_sample_width,
      g_result_width    => c_inner_width,
      g_result_headroom => c_inner_width - c_sample_width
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
      o_room        => room,
      i_ready       => ready,
      i_valid       => result_valid,
      i_last        => result_last,
      i_result_i    => result_i,
      i_result_q    => result_q,
      i_error       => result_error
    );

  core : entity dsp_coproc.resampler_core_1_0
    port map (
      i_clk            => i_clk,
      i_reset          => i_reset,
      i_step           => unsigned(settings(1)),
      i_start_position => unsigned(settings(2)),
      i_results        => unsigned(settings(3)(31 downto 0)),
      i_start          => start,
      i_valid          => valid,
      i_last           => last,
      i_i              => in_i,
      i_q              => in_q,
      o_ready          => ready,
      i_room           => room,
      o_valid          => result_valid,
      o_last           => result_last,
      o_error          => result_error,
      o_i              => result_i,
      o_q              => result_q
    );

end architecture;
