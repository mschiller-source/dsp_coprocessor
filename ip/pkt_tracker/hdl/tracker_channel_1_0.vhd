--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   tracker_channel_1_0
-- Description: One satellite of the tracking block: takes the carrier off the samples, and gives them to
--              tracker_code_1_0. Its records wait here until the block sends them.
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
use dsp_coproc.pkg_tracker_1_0.all;

entity tracker_channel_1_0 is
  port (
    i_clk            : in  std_logic;
    i_reset          : in  std_logic;  -- synchronous, active high

    -- See tracker_code_1_0
    i_settings       : in  t_word_array(0 to c_tracker_channel_words-1);
    i_pattern_length : in  unsigned(5 downto 0);
    i_pattern        : in  std_logic_vector(c_tracker_pattern-1 downto 0);
    i_boc            : in  std_logic_vector(0 to c_tracker_shapes-1);
    i_start          : in  std_logic;
    i_fetch          : in  std_logic;
    o_ready          : out std_logic;
    i_weight_write   : in  std_logic;
    i_weight_address : in  unsigned(5 downto 0);
    i_weight         : in  t_tracker_weight;
    o_request        : out std_logic_vector(0 to 1);
    o_address        : out t_tracker_code_addresses;
    i_grant          : in  std_logic_vector(0 to 1);
    i_word_valid     : in  std_logic_vector(0 to 1);
    i_word           : in  t_word;

    i_valid          : in  std_logic;
    i_last           : in  std_logic;
    -- The same sample, c_sincos_latency-1 clocks later
    i_i              : in  t_tracker_sample;
    i_q              : in  t_tracker_sample;
    -- Samples of the packet up to the one that has left the first correlator, for the end of a record
    i_number         : in  unsigned(31 downto 0);

    -- Records that wait. The sums may still be on their way when the record is there.
    o_records        : out unsigned(2 downto 0);
    o_record_valid   : out std_logic;
    i_record_ready   : in  std_logic;
    o_record_number  : out unsigned(31 downto 0);
    o_record_rest    : out std_logic;
    o_sum_valid      : out std_logic;
    i_sum_ready      : in  std_logic;
    o_sum_i          : out t_tracker_sum;
    o_sum_q          : out t_tracker_sum
  );
end entity;

architecture rtl of tracker_channel_1_0 is

  constant c_mixer_latency : positive := 4;
  constant c_product_width : positive := c_tracker_sample_width + c_coefficient_width;
  -- The mixer and the code work side by side, and end at the same time
  constant c_code_delay    : positive := c_sincos_latency + c_mixer_latency - c_tracker_mixer_stage;

  signal phase             : t_phase;
  signal phase_step        : t_phase;
  signal cosine            : signed(c_coefficient_width-1 downto 0);
  signal sine              : signed(c_coefficient_width-1 downto 0);

  -- The satellites are far away from each other in the FPGA, so each has a register for the sample, outside of the DSPs
  signal sample_i          : t_tracker_sample;
  signal sample_q          : t_tracker_sample;
  attribute keep           : string;
  attribute keep of sample_i : signal is "true";
  attribute keep of sample_q : signal is "true";

  -- I * cosine + Q * sine, and Q * cosine - I * sine: two DSP48E2 each, one after the other
  signal first_i           : t_tracker_sample;
  signal first_q           : t_tracker_sample;
  signal first_cosine      : signed(c_coefficient_width-1 downto 0);
  signal second_i          : t_tracker_sample;
  signal second_i_2        : t_tracker_sample;
  signal second_q          : t_tracker_sample;
  signal second_q_2        : t_tracker_sample;
  signal second_sine       : signed(c_coefficient_width-1 downto 0);
  signal second_sine_2     : signed(c_coefficient_width-1 downto 0);
  signal i_cosine          : signed(c_product_width-1 downto 0);
  signal q_cosine          : signed(c_product_width-1 downto 0);
  signal i_sine            : signed(c_product_width-1 downto 0);
  signal q_sine            : signed(c_product_width-1 downto 0);
  signal i_part            : signed(c_product_width downto 0);
  signal q_part            : signed(c_product_width downto 0);
  signal mixed_i           : signed(c_product_width downto 0);
  signal mixed_q           : signed(c_product_width downto 0);
  constant c_half          : signed(c_product_width downto 0) := to_signed(2**(c_coefficient_width-1), c_product_width + 1);

  signal valid_delay       : std_logic_vector(1 to c_code_delay) := (others => '0');
  signal last_delay        : std_logic_vector(1 to c_code_delay);

  signal record_ends       : std_logic;
  signal record_rest       : std_logic;
  signal sum_valid         : std_logic;
  signal sum_i             : t_tracker_sum;
  signal sum_q             : t_tracker_sum;
  signal records_free      : std_logic;
  signal sums_free         : std_logic;
  signal record_in         : std_logic_vector(32 downto 0);
  signal record_out        : std_logic_vector(32 downto 0);
  signal sums_in           : std_logic_vector(2*c_tracker_sum_width-1 downto 0);
  signal sums_out          : std_logic_vector(2*c_tracker_sum_width-1 downto 0);
  signal records           : unsigned(3 downto 0);

begin

  ------------------------------------------------------------------------------
  -- Carrier
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if i_fetch = '1' then
        phase      <= unsigned(i_settings(1)(c_phase_width-1 downto 0));
        phase_step <= unsigned(i_settings(0)(c_phase_width-1 downto 0));
      elsif i_valid = '1' then
        phase      <= phase + phase_step;
        phase_step <= phase_step + unsigned(i_settings(2)(c_phase_width-1 downto 0));
      end if;
    end if;
  end process;

  sincos : entity dsp_coproc.nco_sincos_1_0
    port map (
      i_clk   => i_clk,
      i_phase => phase(c_phase_width-1 downto c_phase_width-c_sincos_phase_width),
      o_i     => cosine,
      o_q     => sine
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      sample_i      <= i_i;
      sample_q      <= i_q;

      first_i       <= sample_i;
      first_q       <= sample_q;
      first_cosine  <= cosine;
      i_cosine      <= first_i * first_cosine;
      q_cosine      <= first_q * first_cosine;
      i_part        <= i_cosine + c_half;
      q_part        <= q_cosine + c_half;

      second_i      <= sample_i;
      second_q      <= sample_q;
      second_sine   <= sine;
      second_i_2    <= second_i;
      second_q_2    <= second_q;
      second_sine_2 <= second_sine;
      i_sine        <= second_i_2 * second_sine_2;
      q_sine        <= second_q_2 * second_sine_2;
      mixed_i       <= i_part + q_sine;
      mixed_q       <= q_part - i_sine;

      valid_delay   <= i_valid & valid_delay(1 to c_code_delay-1);
      last_delay    <= i_last & last_delay(1 to c_code_delay-1);
      if i_reset = '1' then
        valid_delay <= (others => '0');
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Code
  ------------------------------------------------------------------------------
  code : entity dsp_coproc.tracker_code_1_0
    port map (
      i_clk            => i_clk,
      i_reset          => i_reset,
      i_settings       => i_settings(3 to c_tracker_channel_words-1),
      i_pattern_length => i_pattern_length,
      i_pattern        => i_pattern,
      i_boc            => i_boc,
      i_start          => i_start,
      i_fetch          => i_fetch,
      o_ready          => o_ready,
      i_weight_write   => i_weight_write,
      i_weight_address => i_weight_address,
      i_weight         => i_weight,
      o_request        => o_request,
      o_address        => o_address,
      i_grant          => i_grant,
      i_word_valid     => i_word_valid,
      i_word           => i_word,
      i_valid          => valid_delay(c_code_delay),
      i_last           => last_delay(c_code_delay),
      -- The sample is half as large as before, so the upper bits are all the same and it always fits
      i_i              => mixed_i(c_coefficient_width+c_tracker_sample_width-1 downto c_coefficient_width),
      i_q              => mixed_q(c_coefficient_width+c_tracker_sample_width-1 downto c_coefficient_width),
      o_record         => record_ends,
      o_record_rest    => record_rest,
      o_sum_valid      => sum_valid,
      o_sum_i          => sum_i,
      o_sum_q          => sum_q
    );

  ------------------------------------------------------------------------------
  -- Room for four records, see the end of pkt_tracker_1_0 for why that is enough
  ------------------------------------------------------------------------------
  record_in <= record_rest & std_logic_vector(i_number);
  sums_in   <= std_logic_vector(sum_q) & std_logic_vector(sum_i);

  record_fifo : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => record_in'length, g_depth_log2 => 3, g_ram_style => "distributed")
    port map (
      i_clk   => i_clk,
      i_reset => i_reset,
      i_data  => record_in,
      i_valid => record_ends,
      o_ready => records_free,
      o_data  => record_out,
      o_valid => o_record_valid,
      i_ready => i_record_ready,
      o_count => records
    );

  sum_fifo : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => sums_in'length, g_depth_log2 => 5, g_ram_style => "distributed")
    port map (
      i_clk   => i_clk,
      i_reset => i_reset,
      i_data  => sums_in,
      i_valid => sum_valid,
      o_ready => sums_free,
      o_data  => sums_out,
      o_valid => o_sum_valid,
      i_ready => i_sum_ready,
      o_count => open
    );

  o_records       <= records(2 downto 0) when records < 7 else to_unsigned(7, 3);
  o_record_number <= unsigned(record_out(31 downto 0));
  o_record_rest   <= record_out(32);
  o_sum_i         <= signed(sums_out(c_tracker_sum_width-1 downto 0));
  o_sum_q         <= signed(sums_out(2*c_tracker_sum_width-1 downto c_tracker_sum_width));

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      assert i_reset = '1' or ((records_free = '1' or record_ends = '0') and (sums_free = '1' or sum_valid = '0'))
        report "no room for a record" severity failure;
    end if;
  end process;

end architecture;
