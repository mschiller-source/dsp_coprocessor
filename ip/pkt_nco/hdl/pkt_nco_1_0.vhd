--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_nco_1_0
-- Description: Block with a numerically controlled oscillator. The first output is the input unchanged,
--              the second one exp(2j * pi * phase), sample for sample, with the cosine in I and the
--              sine in Q.
--
-- Settings, where 2**48 is a full turn:
--   0  gain word, see pkt_shell, for the second output. With a gain of 1 its 18 bits are the top of the 32.
--   1  47:0 phase step for each sample: the frequency, times 2**48 / sample rate. Negative ones as 2**48 - x.
--   2  47:0 phase of the first sample
--   3  47:0 what the phase step grows by with each sample, for a chirp. Can be negative.
--   4  5:0  dither: 0 for none, or n = 1 to 48 to add a random number of n bits, -2**(n-1) to
--           2**(n-1) - 1, to the phase of each sample. It does not add up from one sample to the next.
--      63:32 seed of the random numbers. The same seed gives the same ones in every packet.
--
-- So sample n has the phase start + n * step + n * (n - 1) / 2 * growth, plus the dither.
--
-- Dither turns spurs into noise. Without it they are 120 to 135 dB down at most frequencies, but only
-- 104 dB at the worst ones, which repeat after a few samples. With n = 29 they are 111 dB down there too,
-- for 1 dB more noise. More than that helps little, and each bit from 31 on adds 6 dB of noise.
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
use dsp_coproc.pkg_nco_1_0.all;

entity pkt_nco_1_0 is
  generic (
    g_block_id    : natural range 0 to 255
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;  -- synchronous, active high
    i_in          : in  t_stream;
    o_in_ready    : out std_logic;
    o_out_1       : out t_stream;
    i_out_1_ready : in  std_logic;
    o_out_2       : out t_stream;
    i_out_2_ready : in  std_logic
  );
end entity;

architecture rtl of pkt_nco_1_0 is

  constant c_latency    : positive := 1 + c_sincos_latency;

  signal settings       : t_word_array(0 to 4);
  signal settings_ok    : std_logic;
  signal dither_bits    : unsigned(5 downto 0);
  signal dither_mask    : t_phase;
  signal dither_half    : t_phase;
  signal first_phase    : t_phase;

  signal start          : std_logic;
  signal start_late     : std_logic := '0';  -- next to the adders: it comes long before the first sample
  attribute max_fanout  : integer;
  attribute max_fanout of start_late : signal is 40;
  signal valid          : std_logic;
  signal last           : std_logic;
  signal valid_delay    : std_logic_vector(1 to c_latency) := (others => '0');
  signal last_delay     : std_logic_vector(1 to c_latency);

  signal phase_step     : t_phase;
  signal phase          : t_phase;
  signal random         : t_random;
  signal dithered       : t_phase;
  signal result_i       : signed(c_coefficient_width-1 downto 0);
  signal result_q       : signed(c_coefficient_width-1 downto 0);

begin

  dither_bits <= unsigned(settings(4)(5 downto 0));
  settings_ok <= '1' when dither_bits <= c_phase_width else '0';

  shell : entity dsp_coproc.pkt_shell_1_0
    generic map (
      g_block_id       => g_block_id,
      g_settings_words => 5,
      g_two_outputs    => true,
      g_core_latency   => c_latency,
      g_result_width   => c_coefficient_width
    )
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      i_in_1        => i_in,
      o_in_1_ready  => o_in_ready,
      o_in_2_ready  => open,
      o_out_1       => o_out_1,
      i_out_1_ready => i_out_1_ready,
      o_out_2       => o_out_2,
      i_out_2_ready => i_out_2_ready,
      o_settings    => settings,
      i_settings_ok => settings_ok,
      o_room        => open,
      o_active      => open,
      o_start       => start,
      o_valid       => valid,
      o_last        => last,
      o_first_i     => open,
      o_first_q     => open,
      o_second_i    => open,
      o_second_q    => open,
      i_valid       => valid_delay(c_latency),
      i_last        => last_delay(c_latency),
      i_result_i    => result_i,
      i_result_q    => result_q
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      -- The settings are there at least three clocks before the start. The random number that is added
      -- to each phase has no sign: half of its range is taken off here, once.
      for k in 0 to c_phase_width-1 loop
        dither_mask(k) <= '1' when k < dither_bits else '0';
        dither_half(k) <= '1' when k + 1 = dither_bits else '0';
      end loop;
      first_phase <= unsigned(settings(2)(c_phase_width-1 downto 0)) - dither_half;

      start_late <= start;
      if start_late = '1' then
        phase      <= first_phase;
        phase_step <= unsigned(settings(1)(c_phase_width-1 downto 0));
        random     <= f_random_first(settings(4)(63 downto 32));
      elsif valid = '1' then
        phase      <= phase + phase_step;
        phase_step <= phase_step + unsigned(settings(3)(c_phase_width-1 downto 0));
        random     <= f_random_next(random);
      end if;
      dithered <= phase + (random(random'high downto random'length-c_phase_width) and dither_mask);

      valid_delay <= valid & valid_delay(1 to c_latency-1);
      last_delay  <= last & last_delay(1 to c_latency-1);
      if i_reset = '1' then
        valid_delay <= (others => '0');
      end if;
    end if;
  end process;

  sincos : entity dsp_coproc.nco_sincos_1_0
    port map (
      i_clk   => i_clk,
      i_phase => dithered(c_phase_width-1 downto c_phase_width-c_sincos_phase_width),
      o_i     => result_i,
      o_q     => result_q
    );

end architecture;
