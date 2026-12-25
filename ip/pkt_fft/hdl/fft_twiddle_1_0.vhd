--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fft_twiddle_1_0
-- Description: Multiplies the output of a stage of the FFT, or of a pair of them, by the twiddle factors
--                W(e) = exp(-2j * pi * e / M), where M = 2**g_size_log2.
--              After one stage e is n * k, where k is 0 for the sums and 1 for the differences and n
--              counts the samples of each. After a pair the results come in the order k = 0, 2, 1, 3.
--
-- The table has a quarter of the circle, times 2**17 - 1. The factor that all of them have in common
-- makes the result smaller by 8e-6, which is the same for all outputs of the FFT.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;

library dsp_coproc;
use dsp_coproc.pkg_pkt_shell_1_0.all;
use dsp_coproc.pkg_fft_1_0.all;
use dsp_coproc.pkg_sine_1_0.all;

entity fft_twiddle_1_0 is
  generic (
    g_size_log2 : positive range 3 to 16;
    g_pair      : boolean  -- after two stages
  );
  port (
    i_clk       : in  std_logic;
    i_clear     : in  std_logic;  -- synchronous, active high: at a reset, and before a packet

    -- Stable for a whole packet, from some clocks before its first sample
    i_bypass    : in  std_logic;
    i_paired    : in  std_logic;  -- for g_pair: the first of the two stages is not bypassed

    i_sample    : in  t_fft_sample;
    o_sample    : out t_fft_sample;
    o_saturated : out std_logic
  );
end entity;

architecture rtl of fft_twiddle_1_0 is

  constant c_table_log2   : positive := g_size_log2 - 2;
  constant c_amplitude    : real     := 2.0**(c_coefficient_width-1) - 1.0;
  subtype t_factor is signed(c_coefficient_width-1 downto 0);
  type t_table is array (0 to 2**c_table_log2-1) of std_logic_vector(2*c_coefficient_width-1 downto 0);

  function f_table return t_table is
    variable result : t_table;
    variable angle  : real;
  begin
    for k in result'range loop
      angle     := MATH_2_PI * real(k) / 2.0**g_size_log2;
      result(k) := std_logic_vector(to_signed(integer(round(c_amplitude * f_sine(angle))), c_coefficient_width))
                 & std_logic_vector(to_signed(integer(round(c_amplitude * f_cosine(angle))), c_coefficient_width));
    end loop;
    return result;
  end function;

  function f_rom_style return string is
  begin
    if c_table_log2 >= 8 then
      return "block";
    end if;
    return "distributed";
  end function;
  constant c_rom_style    : string  := f_rom_style;
  constant c_table        : t_table := f_table;
  attribute rom_style     : string;
  attribute rom_style of c_table : constant is c_rom_style;

  function f_block_log2 return positive is
  begin
    if g_pair then
      return g_size_log2 - 2;
    end if;
    return g_size_log2 - 1;
  end function;
  constant c_block_log2   : positive := f_block_log2;

  constant c_table_latency : positive := 3;
  constant c_latency      : positive := c_table_latency + 4 + c_shift_round_latency;

  -- Copies next to where they are used, because the originals are far away and go to all stages
  signal clear            : std_logic := '1';
  attribute keep          : string;
  attribute keep of clear : signal is "true";  -- or synthesis makes one register of the copies in all units
  signal bypass           : std_logic := '1';
  signal paired           : std_logic;

  signal count            : unsigned(g_size_log2-1 downto 0) := (others => '0');
  signal step             : unsigned(1 downto 0);
  signal exponent         : unsigned(g_size_log2-1 downto 0) := (others => '0');
  signal quadrant         : unsigned(1 downto 0);
  signal exchange         : std_logic;  -- of sine and cosine
  signal negative_i       : std_logic;
  signal negative_q       : std_logic;
  signal table_data       : std_logic_vector(2*c_coefficient_width-1 downto 0);
  signal table_data_2     : std_logic_vector(2*c_coefficient_width-1 downto 0);
  signal w_i              : t_factor;
  signal w_q              : t_factor;
  -- Behind an adder, so not in the DSPs: they can be far away, and have a register of their own
  attribute keep of w_i   : signal is "true";
  attribute keep of w_q   : signal is "true";

  signal samples          : t_fft_sample_array(1 to c_latency) := (others => c_fft_idle);
  signal product_i        : signed(c_data_width+c_coefficient_width downto 0);
  signal product_q        : signed(c_data_width+c_coefficient_width downto 0);
  signal result_i         : t_fft_part;
  signal result_q         : t_fft_part;
  signal saturated        : std_logic_vector(1 to 2);

  -- One LUT for each bit, in front of the carry chain
  function f_choose(
    a, b                  : t_factor;
    use_b                 : std_logic;
    negative              : std_logic
  ) return t_factor is
    variable value        : t_factor;
  begin
    value := b when use_b = '1' else a;
    if negative = '1' then
      value := not value;
    end if;
    return value + ('0' & negative);
  end function;

begin

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      clear  <= i_clear;
      bypass <= i_bypass;
      paired <= i_paired;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Exponent
  ------------------------------------------------------------------------------
  gen_step : if g_pair generate
    step <= count(g_size_log2-2) & (count(g_size_log2-1) and paired);
  else generate
    step <= '0' & count(g_size_log2-1);
  end generate;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if i_sample.valid = '1' then
        count    <= count + 1;
        exponent <= exponent + step;
        if (and count(c_block_log2-1 downto 0)) = '1' then
          exponent <= (others => '0');
        end if;
      end if;
      if clear = '1' then
        count    <= (others => '0');
        exponent <= (others => '0');
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Twiddle factor
  ------------------------------------------------------------------------------
  process (i_clk)
    variable cosine : t_factor;
    variable sine   : t_factor;
  begin
    if rising_edge(i_clk) then
      table_data   <= c_table(to_integer(exponent(c_table_log2-1 downto 0)));
      table_data_2 <= table_data;
      quadrant     <= exponent(g_size_log2-1 downto g_size_log2-2);

      cosine := signed(table_data_2(c_coefficient_width-1 downto 0));
      sine   := signed(table_data_2(2*c_coefficient_width-1 downto c_coefficient_width));
      -- cosine - j * sine, times -j for each quarter of the circle. e is less than 3/4 * M.
      exchange     <= quadrant(0);
      negative_i   <= quadrant(0) or quadrant(1);
      negative_q   <= not quadrant(1);
      w_i          <= f_choose(cosine, sine, exchange, negative_i);
      w_q          <= f_choose(sine, cosine, exchange, negative_q);
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Multiplication
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      samples <= i_sample & samples(1 to c_latency-1);
      if clear = '1' then
        for k in samples'range loop
          samples(k).valid <= '0';
        end loop;
      end if;
    end if;
  end process;

  multiply : entity dsp_coproc.complex_mult_1_0
    generic map (g_a_width => c_data_width, g_b_width => c_coefficient_width)
    port map (
      i_clk => i_clk,
      i_a_i => samples(c_table_latency).i,
      i_a_q => samples(c_table_latency).q,
      i_b_i => w_i,
      i_b_q => w_q,
      o_p_i => product_i,
      o_p_q => product_q
    );

  round_i : entity dsp_coproc.shift_round_1_0
    generic map (g_in_width => product_i'length, g_out_width => c_data_width,
                 g_base_shift => c_coefficient_width - 1, g_variable => false)
    port map (i_clk => i_clk, i_data => product_i, o_data => result_i, o_saturated => saturated(1));
  round_q : entity dsp_coproc.shift_round_1_0
    generic map (g_in_width => product_q'length, g_out_width => c_data_width,
                 g_base_shift => c_coefficient_width - 1, g_variable => false)
    port map (i_clk => i_clk, i_data => product_q, o_data => result_q, o_saturated => saturated(2));

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      o_sample    <= samples(c_latency);
      o_saturated <= '0';
      if bypass = '0' then
        o_sample.i  <= result_i;
        o_sample.q  <= result_q;
        o_saturated <= samples(c_latency).valid and (or saturated);
      end if;
      if clear = '1' then
        o_sample.valid <= '0';
      end if;
    end if;
  end process;

end architecture;
