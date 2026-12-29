--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   resampler_half_band_1_0
-- Description: Doubles the sample rate of I or Q. For each sample x(n) that goes in, two come out:
--                o_even = x(n-16)
--                o_odd  = the value in the middle between x(n-16) and x(n-15), a filter over x(n-31) to x(n)
--              They come c_half_band_latency clocks after x(n). There can be any number of clocks between samples.
--
-- With g_channels = 2 the samples of two signals take turns, for example I and Q, and so do the results.
--
-- The filter is two DSP cascades of 8. The tap in place k of a cascade works k clocks after the first one, so its
-- samples are delayed by k clocks.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_resampler_1_0.all;

entity resampler_half_band_1_0 is
  generic (
    g_channels         : positive := 1;
    g_sample_width     : positive := c_sample_width;
    g_inner_width      : positive := c_inner_width;
    g_multiplier_width : positive := 27;  -- see resampler_tap_1_0
    g_max_fanout       : positive := 200  -- registers of the delay line that one copy of i_valid moves
  );
  port (
    i_clk   : in  std_logic;
    i_valid : in  std_logic;
    i_data  : in  signed(g_sample_width-1 downto 0);
    o_even  : out signed(g_inner_width-1 downto 0);
    o_odd   : out signed(g_inner_width-1 downto 0)
  );
end entity;

architecture rtl of resampler_half_band_1_0 is

  constant c_rows       : positive := c_half_band_pairs/2;
  constant c_half_step  : signed(47 downto 0) := to_signed(2**16, 48);  -- to round to the nearest

  type t_samples is array (0 to g_channels*(2*c_half_band_pairs-1)) of signed(g_sample_width-1 downto 0);
  -- The newest sample in place 0. The taps are at every g_channels-th place, so they see one signal after the other.
  signal line           : t_samples;

  -- One bit moves the whole line, so there are several copies of it
  signal valid          : std_logic := '0';
  signal data           : signed(g_sample_width-1 downto 0);
  attribute max_fanout  : integer;
  attribute max_fanout of valid : signal is g_max_fanout;

  type t_sums is array (0 to 1, 0 to c_rows-1) of signed(47 downto 0);
  signal sum            : t_sums;
  signal total          : signed(47 downto 0);
  signal even           : signed(g_sample_width-1 downto 0);

begin

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      valid <= i_valid;
      data  <= i_data;
      if valid = '1' then
        line <= data & line(0 to line'high-1);
      end if;
      total <= sum(0, c_rows-1) + sum(1, c_rows-1);
    end if;
  end process;

  gen_columns : for column in 0 to 1 generate
    gen_rows : for row in 0 to c_rows-1 generate
      constant c_pair   : natural := 2*row + column;
      signal before     : signed(g_sample_width-1 downto 0);
      signal behind     : signed(g_sample_width-1 downto 0);
      signal sum_before : signed(47 downto 0);
    begin
      delay_before : entity dsp_coproc.resampler_delay_1_0
        generic map (g_width => g_sample_width, g_clocks => row)
        port map (i_clk => i_clk, i_data => line(g_channels*(c_half_band_pairs + c_pair)), o_data => before);
      delay_behind : entity dsp_coproc.resampler_delay_1_0
        generic map (g_width => g_sample_width, g_clocks => row)
        port map (i_clk => i_clk, i_data => line(g_channels*(c_half_band_pairs - 1 - c_pair)), o_data => behind);

      gen_first : if row = 0 generate
        sum_before <= c_half_step when column = 0 else (others => '0');
      else generate
        sum_before <= sum(column, row-1);
      end generate;

      tap : entity dsp_coproc.resampler_tap_1_0
        generic map (g_width => g_sample_width, g_coefficient => c_half_band(c_pair), g_subtract => false,
                     g_multiplier_width => g_multiplier_width)
        port map (i_clk => i_clk, i_first => before, i_second => behind, i_sum => sum_before, o_sum => sum(column, row));
    end generate;
  end generate;

  delay_even : entity dsp_coproc.resampler_delay_1_0
    generic map (g_width => g_sample_width, g_clocks => c_half_band_latency - 2)
    port map (i_clk => i_clk, i_data => line(g_channels*c_half_band_pairs), o_data => even);

  o_even <= resize(even, g_inner_width);
  o_odd  <= total(17 + g_inner_width - 1 downto 17);

end architecture;
