--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_complex_mult_1_0
-- Description: Block that multiplies two streams, sample by sample. The first one is used with 27
--              bits, the second one with 18, such as coefficients or the output of an NCO.
--              Full scale times full scale is full scale.
--
-- Settings: only the gain word, see pkt_shell.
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

entity pkt_complex_mult_1_0 is
  generic (
    g_block_id    : natural range 0 to 255
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;  -- synchronous, active high
    i_in_1        : in  t_stream;
    o_in_1_ready  : out std_logic;
    i_in_2        : in  t_stream;
    o_in_2_ready  : out std_logic;
    o_out         : out t_stream;
    i_out_ready   : in  std_logic
  );
end entity;

architecture rtl of pkt_complex_mult_1_0 is

  constant c_latency  : positive := 4 + c_shift_round_latency;
  -- Each part of the product is a sum of two, so it can be twice full scale
  constant c_headroom : positive := 1;

  signal valid        : std_logic;
  signal last         : std_logic;
  signal first_i      : signed(c_data_width-1 downto 0);
  signal first_q      : signed(c_data_width-1 downto 0);
  signal second_i     : signed(c_coefficient_width-1 downto 0);
  signal second_q     : signed(c_coefficient_width-1 downto 0);
  signal product_i    : signed(c_data_width+c_coefficient_width downto 0);
  signal product_q    : signed(c_data_width+c_coefficient_width downto 0);
  signal valid_delay  : std_logic_vector(1 to c_latency) := (others => '0');
  signal last_delay   : std_logic_vector(1 to c_latency);
  signal result_i     : signed(c_data_width-1 downto 0);
  signal result_q     : signed(c_data_width-1 downto 0);
  signal saturated    : std_logic_vector(1 to 2);

begin

  shell : entity dsp_coproc.pkt_shell_1_0
    generic map (
      g_block_id        => g_block_id,
      g_two_inputs      => true,
      g_core_latency    => c_latency,
      g_result_headroom => c_headroom
    )
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      i_in_1        => i_in_1,
      o_in_1_ready  => o_in_1_ready,
      i_in_2        => i_in_2,
      o_in_2_ready  => o_in_2_ready,
      o_out_1       => o_out,
      i_out_1_ready => i_out_ready,
      o_out_2       => open,
      o_settings    => open,
      o_room        => open,
      o_active      => open,
      o_start       => open,
      o_valid       => valid,
      o_last        => last,
      o_first_i     => first_i,
      o_first_q     => first_q,
      o_second_i    => second_i,
      o_second_q    => second_q,
      i_valid       => valid_delay(c_latency),
      i_last        => last_delay(c_latency),
      i_result_i    => result_i,
      i_result_q    => result_q,
      i_saturated   => or saturated
    );

  multiply : entity dsp_coproc.complex_mult_1_0
    generic map (g_a_width => c_data_width, g_b_width => c_coefficient_width)
    port map (
      i_clk => i_clk,
      i_a_i => first_i,
      i_a_q => first_q,
      i_b_i => second_i,
      i_b_q => second_q,
      o_p_i => product_i,
      o_p_q => product_q
    );

  -- The product has 26 + 17 bits behind the point, the result 26 - headroom
  round_i : entity dsp_coproc.shift_round_1_0
    generic map (g_in_width => product_i'length, g_out_width => c_data_width,
                 g_base_shift => c_coefficient_width - 1 + c_headroom, g_variable => false)
    port map (i_clk => i_clk, i_data => product_i, o_data => result_i, o_saturated => saturated(1));
  round_q : entity dsp_coproc.shift_round_1_0
    generic map (g_in_width => product_q'length, g_out_width => c_data_width,
                 g_base_shift => c_coefficient_width - 1 + c_headroom, g_variable => false)
    port map (i_clk => i_clk, i_data => product_q, o_data => result_q, o_saturated => saturated(2));

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      valid_delay <= valid & valid_delay(1 to c_latency-1);
      last_delay  <= last & last_delay(1 to c_latency-1);
      if i_reset = '1' then
        valid_delay <= (others => '0');
      end if;
    end if;
  end process;

end architecture;
