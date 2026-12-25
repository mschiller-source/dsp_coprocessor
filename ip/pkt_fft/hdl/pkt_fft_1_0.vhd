--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_fft_1_0
-- Description: Block with a streaming FFT or inverse FFT, see fft_core. Every packet can have another size
--              and direction.
--
-- Settings:
--   0  gain word, see pkt_shell
--   1  7:0    size: 2**3 to 2**g_max_log2
--      8      inverse
--      9      the output starts at the most negative frequency, not at 0
--      10     the input starts at the most negative frequency, not at 0
--      31:16  overlap: how many samples of the frame before each frame starts with. Less than the size,
--             and at most half of the largest size.
--      47:32  the first output of each frame that is sent. The ones before it are not.
--      63:48  how many are sent: 1 to all
--   2  2 bits for each stage: the right shift behind it. Bits 1:0 are for the last stage, that
--      combines 2 values, and bits 25:24 for the first one of 8192 points. The ones of stages that the
--      size does not need have no effect.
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
use dsp_coproc.pkg_fft_1_0.all;

entity pkt_fft_1_0 is
  generic (
    g_block_id  : natural range 0 to 255;
    g_max_log2  : positive := 13;
    g_buffers   : positive := 3  -- see fft_core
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

architecture rtl of pkt_fft_1_0 is

  -- The core takes no input while it repeats the overlap of a frame. With N points and an overlap of M the
  -- samples can come at (N-M)/N per clock, so M*(N-M)/N of them come meanwhile, which is N/4 at most. They
  -- wait in a FIFO, or the blocks before the FFT would have to stop each time.
  constant c_waiting_log2 : positive := maximum(g_max_log2 - 2, 5);
  signal fifo_data     : std_logic_vector(t_word'length+c_tuser_width downto 0);
  signal waiting       : t_stream;
  signal waiting_ready : std_logic;

  signal settings      : t_word_array(0 to 2);
  signal fft_settings  : t_fft_settings;
  signal sizes_ok      : std_logic;
  signal outputs_end   : unsigned(16 downto 0);
  signal settings_ok   : std_logic;
  signal start         : std_logic;
  signal sample        : t_fft_sample;
  signal last          : std_logic;
  signal ready         : std_logic;
  signal room          : std_logic;
  signal result        : t_fft_sample;
  signal result_last   : std_logic;
  signal saturated     : std_logic;

begin

  fft_settings <= (
    size_log2       => unsigned(settings(1)(3 downto 0)),
    inverse         => settings(1)(8),
    output_centered => settings(1)(9),
    input_centered  => settings(1)(10),
    overlap         => unsigned(settings(1)(31 downto 16)),
    first           => unsigned(settings(1)(47 downto 32)),
    count           => unsigned(settings(1)(63 downto 48)),
    shifts          => settings(2)(31 downto 0));

  -- In two steps. The answer is still there together with the last word of the settings, because all that is
  -- checked here is in the word before it.
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      outputs_end <= resize(fft_settings.first, 17) + fft_settings.count;
      sizes_ok    <= '1';
      if unsigned(settings(1)(7 downto 0)) < 3 or unsigned(settings(1)(7 downto 0)) > g_max_log2
        or fft_settings.overlap >= shift_left(to_unsigned(1, 17), to_integer(fft_settings.size_log2))
        or fft_settings.overlap > 2**(g_max_log2-1) or fft_settings.count = 0 then
        sizes_ok  <= '0';
      end if;
    end if;
  end process;
  settings_ok <= '1' when sizes_ok = '1'
                 and outputs_end <= shift_left(to_unsigned(1, 17), to_integer(fft_settings.size_log2)) else '0';

  input_fifo : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => t_word'length + c_tuser_width + 1, g_depth_log2 => c_waiting_log2, g_slow_ram => true)
    port map (
      i_clk   => i_clk,
      i_reset => i_reset,
      i_data  => i_in.last & i_in.user & i_in.data,
      i_valid => i_in.valid,
      o_ready => o_in_ready,
      o_data  => fifo_data,
      o_valid => waiting.valid,
      i_ready => waiting_ready,
      o_count => open
    );
  waiting.data <= fifo_data(t_word'length-1 downto 0);
  waiting.user <= fifo_data(t_word'length+c_tuser_width-1 downto t_word'length);
  waiting.last <= fifo_data(fifo_data'high);

  shell : entity dsp_coproc.pkt_shell_1_0
    generic map (
      g_block_id       => g_block_id,
      g_settings_words => 3,
      g_buffered       => true,
      g_core_latency   => 9
    )
    port map (
      i_clk            => i_clk,
      i_reset          => i_reset,
      i_in_1           => waiting,
      o_in_1_ready     => waiting_ready,
      o_in_2_ready     => open,
      o_out_1          => o_out,
      i_out_1_ready    => i_out_ready,
      o_out_2          => open,
      o_settings       => settings,
      i_settings_ok    => settings_ok,
      o_active         => open,
      o_start          => start,
      o_valid          => sample.valid,
      o_last           => last,
      o_first_i        => sample.i,
      o_first_q        => sample.q,
      o_second_i       => open,
      o_second_q       => open,
      i_ready          => ready,
      o_room           => room,
      i_valid          => result.valid,
      i_last           => result_last,
      i_result_i       => result.i,
      i_result_q       => result.q,
      i_saturated      => saturated
    );

  core : entity dsp_coproc.fft_core_1_0
    generic map (g_max_log2 => g_max_log2, g_buffers => g_buffers)
    port map (
      i_clk       => i_clk,
      i_reset     => i_reset,
      i_start     => start,
      i_settings  => fft_settings,
      i_sample    => sample,
      i_last      => last,
      o_ready     => ready,
      i_room      => room,
      o_sample    => result,
      o_last      => result_last,
      o_saturated => saturated
    );

end architecture;
