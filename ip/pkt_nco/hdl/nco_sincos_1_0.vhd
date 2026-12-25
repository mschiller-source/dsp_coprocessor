--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   nco_sincos_1_0
-- Description: Cosine and sine of a phase, 18 bits each, a new one in every clock
--
-- A table has the sine in the middle of each of 1024 steps of a quarter turn. It is read twice in each
-- clock, through the two ports of one block RAM: at a step for the sine, and at the same step counted
-- from the other end for the cosine.
--
-- That alone would be exact to 12 bits of the phase, with spurs at -72 dB. The next 17 bits say how far
-- the phase is from the middle of its step, d, and correct both to the first order. The slope of the sine
-- is the cosine, and the other way round, so the table has all that this needs:
--   sin(a + d) = sin(a) + d * cos(a)
--   cos(a + d) = cos(a) - d * sin(a)
-- What is left out is at most d**2 / 2 = 3e-7, a small part of the last bit of the output.
--
-- The amplitude is 2**17 - 1. No sample is further than 8.0e-6 from the exact one, relative to that, so no
-- spur of any frequency can be above -101.9 dB.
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
use dsp_coproc.pkg_sine_1_0.all;
use dsp_coproc.pkg_nco_1_0.all;

entity nco_sincos_1_0 is
  port (
    i_clk   : in  std_logic;
    i_phase : in  unsigned(c_sincos_phase_width-1 downto 0);  -- 2**29 is a full turn
    -- c_sincos_latency clocks later
    o_i     : out signed(c_coefficient_width-1 downto 0);     -- cosine
    o_q     : out signed(c_coefficient_width-1 downto 0)      -- sine
  );
end entity;

architecture rtl of nco_sincos_1_0 is

  constant c_table_log2    : positive := 10;
  constant c_fine_width    : positive := c_sincos_phase_width - 2 - c_table_log2;
  constant c_table_width   : positive := c_coefficient_width;      -- no sign, so one bit more than the output
  constant c_amplitude     : real     := 2.0**(c_coefficient_width-1) - 1.0;
  constant c_d_width       : positive := 18;
  constant c_d_fraction    : positive := 27;                       -- d in radians has these bits behind the point

  type t_table is array (0 to 2**c_table_log2-1) of std_logic_vector(c_table_width-1 downto 0);

  function f_table return t_table is
    variable result : t_table;
    variable angle  : real;
  begin
    for k in result'range loop
      angle     := MATH_PI_OVER_2 * (real(k) + 0.5) / 2.0**c_table_log2;
      result(k) := std_logic_vector(to_unsigned(integer(round(2.0 * c_amplitude * f_sine(angle))), c_table_width));
    end loop;
    return result;
  end function;

  constant c_table         : t_table := f_table;
  attribute rom_style      : string;
  attribute rom_style of c_table : constant is "block";

  -- The distance from the middle of a step is an odd multiple of 2**-(c_fine_width+1) steps, and a step is
  -- pi / 2 / 2**c_table_log2 radians
  constant c_pi_fraction   : positive := 15;
  constant c_pi            : signed(17 downto 0) := to_signed(integer(round(MATH_PI * 2.0**c_pi_fraction)), 18);
  constant c_d_shift       : positive := (c_fine_width + 1) + 1 + c_table_log2 + c_pi_fraction - c_d_fraction;

  -- The address register of the block RAM. The phase comes from a long adder, and the way from there to the
  -- block RAM needs a clock of its own.
  signal phase             : unsigned(c_sincos_phase_width-1 downto 0);

  signal step              : unsigned(c_table_log2-1 downto 0);
  signal fine              : unsigned(c_fine_width-1 downto 0);
  type t_quadrants is array (1 to c_sincos_latency-3) of unsigned(1 downto 0);
  signal quadrant          : t_quadrants;

  type t_table_pipe is array (1 to 3) of unsigned(c_table_width-1 downto 0);
  signal sine              : t_table_pipe;
  signal cosine            : t_table_pipe;
  signal sine_half         : unsigned(c_table_width downto 0);   -- plus half of the last bit of the output
  signal cosine_half       : unsigned(c_table_width downto 0);

  signal distance          : signed(c_fine_width downto 0);
  signal d_product         : signed(distance'length+c_pi'length-1 downto 0);
  signal d_sum             : signed(distance'length+c_pi'length-1 downto 0);
  signal d                 : signed(c_d_width-1 downto 0);

  -- Two DSP48E2: P = C +- A * B, each with its registers
  constant c_sum_width     : positive := c_table_width + 2 + c_d_fraction;
  subtype t_sum is signed(c_sum_width-1 downto 0);
  signal d_register        : signed(c_d_width-1 downto 0);
  signal sine_register     : signed(c_table_width downto 0);
  signal cosine_register   : signed(c_table_width downto 0);
  signal sine_base         : t_sum;
  signal cosine_base       : t_sum;
  signal sine_base_2       : t_sum;
  signal cosine_base_2     : t_sum;
  signal sine_product      : signed(c_table_width+c_d_width downto 0);
  signal cosine_product    : signed(c_table_width+c_d_width downto 0);
  signal sine_sum          : t_sum;
  signal cosine_sum        : t_sum;
  signal sine_out          : signed(c_coefficient_width-1 downto 0);
  signal cosine_out        : signed(c_coefficient_width-1 downto 0);
  signal result_i          : signed(c_coefficient_width-1 downto 0);
  signal result_q          : signed(c_coefficient_width-1 downto 0);
  -- Without this Vivado takes them into the DSP that comes next, and the sign has to get there in the same clock
  attribute keep           : string;
  attribute keep of result_i : signal is "true";
  attribute keep of result_q : signal is "true";

begin

  assert c_sum_width <= 48 report "too wide for a DSP48E2" severity failure;

  step <= phase(c_fine_width+c_table_log2-1 downto c_fine_width);
  fine <= phase(c_fine_width-1 downto 0);
  d    <= resize(shift_right(d_sum, c_d_shift), c_d_width);

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      phase    <= i_phase;
      quadrant <= phase(phase'high downto phase'high-1) & quadrant(1 to quadrant'high-1);

      -- 2 to 4: the table, and d
      sine(1)     <= unsigned(c_table(to_integer(step)));
      cosine(1)   <= unsigned(c_table(to_integer(not step)));
      sine(2)     <= sine(1);
      cosine(2)   <= cosine(1);
      sine(3)     <= sine(2);
      cosine(3)   <= cosine(2);
      sine_half   <= resize(sine(2), c_table_width + 1) + 1;
      cosine_half <= resize(cosine(2), c_table_width + 1) + 1;

      distance    <= signed((not fine(fine'high)) & fine(fine'high-1 downto 0) & '1');
      d_product   <= distance * c_pi;
      d_sum       <= d_product + 2**(c_d_shift-1);

      -- 5 to 7: the correction
      d_register      <= d;
      sine_register   <= signed('0' & sine(3));
      cosine_register <= signed('0' & cosine(3));
      sine_base       <= shift_left(resize(signed('0' & sine_half), c_sum_width), c_d_fraction);
      cosine_base     <= shift_left(resize(signed('0' & cosine_half), c_sum_width), c_d_fraction);
      cosine_product  <= cosine_register * d_register;
      sine_product    <= sine_register * d_register;
      sine_base_2     <= sine_base;
      cosine_base_2   <= cosine_base;
      sine_sum        <= sine_base_2 + cosine_product;
      cosine_sum      <= cosine_base_2 - sine_product;

      -- 8 to 10: all four quadrants from the first one. A DSP comes before this and another one behind it, so the
      -- sign needs a clock of its own, and the way to the next DSP as well.
      sine_out   <= resize(shift_right(sine_sum, c_d_fraction + 1), c_coefficient_width);
      cosine_out <= resize(shift_right(cosine_sum, c_d_fraction + 1), c_coefficient_width);
      case quadrant(quadrant'high) is
        when "00"   => result_i <= cosine_out;  result_q <= sine_out;
        when "01"   => result_i <= -sine_out;   result_q <= cosine_out;
        when "10"   => result_i <= -cosine_out; result_q <= -sine_out;
        when others => result_i <= sine_out;    result_q <= -cosine_out;
      end case;
      o_i <= result_i;
      o_q <= result_q;
    end if;
  end process;

end architecture;
