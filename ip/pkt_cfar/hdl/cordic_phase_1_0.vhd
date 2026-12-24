--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   cordic_phase_1_0
-- Description: Phase of I + jQ, atan2(Q, I), a new one in every clock, c_cordic_phase_latency clocks of
--              latency. No result is further than 0.001 degree from the exact one, whatever the amplitude.
--              (0, 0) gives 0. The lowest 10 bits of the phase are always 0. Within that error half a turn
--              can come out on either side, as almost +180 or almost -180 degrees.
--
-- First I and Q are moved up together, until the larger one has no more than its sign bit in front of its
-- leading bit. The 22 highest bits of each go into the CORDIC.
--
-- Step k = 0 to 17 turns the vector by atan(2**-k), towards the I axis: the positive or the negative half
-- of it, whichever is nearer. So no input has to be turned before, and the sign of x never changes. It
-- only adds half a turn at the end. The directions of the steps are the address of tables with the sum of
-- the angles, one for 6 steps.
--
-- Largest possible errors, in 1e-6 degrees:
--   437   left after step 17, atan(2**-17)
--    77   bits of I and Q that are not used
--   346   all rounding in the steps. From step 7 on x is not changed: that is 55 of them.
--   125   rounding in the tables, which have 22 bits for a full turn
--   985   together. The largest one found in 134 million tries is 752.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;

library dsp_coproc;
use dsp_coproc.pkg_cfar_1_0.all;

entity cordic_phase_1_0 is
  generic (
    g_width : positive range 2 to 32 := 27
  );
  port (
    i_clk   : in  std_logic;
    i_i     : in  signed(g_width-1 downto 0);
    i_q     : in  signed(g_width-1 downto 0);
    o_phase : out signed(31 downto 0)  -- 2**32 is a full turn
  );
end entity;

architecture rtl of cordic_phase_1_0 is

  constant c_steps         : positive := 18;
  constant c_x_steps       : positive := 7;   -- the first ones, which change x
  constant c_in_width      : positive := 22;
  constant c_width         : positive := c_in_width + 2;  -- the vector gets longer by 1.65
  constant c_phase_width   : positive := 22;

  constant c_table_steps   : positive := 6;
  constant c_tables        : positive := c_steps / c_table_steps;
  subtype t_phase is signed(c_phase_width-1 downto 0);
  type t_table is array (0 to 2**c_table_steps-1) of t_phase;

  -- Bit k of the address is the direction of step first + k, '1' for a negative angle
  function f_table(first : natural) return t_table is
    variable result  : t_table;
    variable address : unsigned(c_table_steps-1 downto 0);
    variable angle   : real;
    variable sum     : real;
  begin
    for n in result'range loop
      address := to_unsigned(n, c_table_steps);
      sum     := 0.0;
      for k in address'range loop
        if first + k = 0 then
          angle := MATH_PI / 4.0;
        else
          angle := f_arctan(1.0 / 2.0**(first + k));
        end if;
        if address(k) = '1' then
          angle := -angle;
        end if;
        sum := sum + angle;
      end loop;
      result(n) := to_signed(integer(round(sum / MATH_2_PI * 2.0**c_phase_width)), c_phase_width);
    end loop;
    return result;
  end function;

  -- a + b / 2**shift, or a - b / 2**shift, with the second one rounded
  function f_add(a : signed; b : signed; shift : natural; subtract : std_logic) return signed is
    variable shifted : signed(a'length-1 downto 0) := resize(shift_right(b, shift), a'length);
    variable carry   : std_logic := subtract;
  begin
    if shift > 0 then
      carry := subtract xor b(shift-1);
    end if;
    for k in shifted'range loop
      shifted(k) := shifted(k) xor subtract;
    end loop;
    return a + shifted + signed'('0' & carry);
  end function;

  signal i_part            : std_logic_vector(31 downto 0);
  signal q_part            : std_logic_vector(31 downto 0);
  signal groups            : std_logic_vector(1 to 3);
  signal i_8               : std_logic_vector(31 downto 0);  -- moved by multiples of 8
  signal q_8               : std_logic_vector(31 downto 0);
  signal i_2               : std_logic_vector(31 downto 0);  -- and of 2
  signal q_2               : std_logic_vector(31 downto 0);

  -- Element k goes into step k
  type t_vector is array (0 to c_steps-1) of signed(c_width-1 downto 0);
  signal x                 : t_vector;
  signal y                 : t_vector;
  signal direction         : std_logic_vector(c_steps-1 downto 0);  -- '1' for a negative angle
  type t_directions is array (0 to c_steps-1) of std_logic_vector(c_steps-1 downto 0);
  signal directions        : t_directions;                          -- of the steps before step k
  signal zero              : std_logic_vector(0 to c_steps);

  type t_angles is array (0 to c_tables-1) of t_phase;
  signal angle             : t_angles;
  -- Vivado ignores it for the tables, but not for the registers of what is read from them
  attribute rom_style      : string;
  attribute rom_style of angle : signal is "distributed";
  signal half_turn         : std_logic;
  signal phase             : t_phase;

  -- Where a bit is different from the next one, in I or in Q
  function f_changes(i : std_logic_vector(31 downto 0); q : std_logic_vector(31 downto 0))
    return std_logic_vector is
  begin
    return (i xor (i(30 downto 0) & '0')) or (q xor (q(30 downto 0) & '0'));
  end function;

begin

  o_phase <= shift_left(resize(phase, 32), 32 - c_phase_width);

  ------------------------------------------------------------------------------
  -- 1 to 4: as large as possible
  ------------------------------------------------------------------------------
  process (i_clk)
    variable i_in    : std_logic_vector(31 downto 0);
    variable q_in    : std_logic_vector(31 downto 0);
    variable empty   : unsigned(1 downto 0);
    variable changes : std_logic_vector(31 downto 0);
  begin
    if rising_edge(i_clk) then
      i_in    := std_logic_vector(shift_left(resize(i_i, 32), 32 - g_width));
      q_in    := std_logic_vector(shift_left(resize(i_q, 32), 32 - g_width));
      i_part  <= i_in;
      q_part  <= q_in;
      groups  <= f_groups(f_changes(i_in, q_in), 8);

      empty   := f_empty(groups);
      i_8     <= f_move_up(i_part, empty, 8);
      q_8     <= f_move_up(q_part, empty, 8);

      empty   := f_empty(f_groups(f_changes(i_8, q_8), 2));
      i_2     <= f_move_up(i_8, empty, 2);
      q_2     <= f_move_up(q_8, empty, 2);

      changes := f_changes(i_2, q_2);
      empty   := '0' & not changes(31);
      x(0)    <= resize(signed(f_move_up(i_2, empty, 1)(31 downto 32-c_in_width)), c_width);
      y(0)    <= resize(signed(f_move_up(q_2, empty, 1)(31 downto 32-c_in_width)), c_width);
      zero(0) <= not (changes(31) or changes(30));
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- 5 to 21: the steps. The last one needs nothing but its direction.
  ------------------------------------------------------------------------------
  directions(0) <= (others => '0');

  gen_directions : for k in 0 to c_steps-1 generate
    direction(k) <= x(k)(c_width-1) xor y(k)(c_width-1);
  end generate;

  gen_steps : for k in 0 to c_steps-2 generate
    constant c_y_width : positive := c_width - k;  -- y gets smaller by a factor of 2 with each step
  begin
    process (i_clk)
      variable y_next : signed(c_width-1 downto 0);
    begin
      if rising_edge(i_clk) then
        y_next := f_add(y(k), x(k), k, not direction(k));
        y(k+1) <= resize(y_next(c_y_width-1 downto 0), c_width);
        if k < c_x_steps then
          x(k+1) <= f_add(x(k), y(k), k, direction(k));
        else
          x(k+1) <= x(k);
        end if;
        directions(k+1)    <= directions(k);
        directions(k+1)(k) <= direction(k);
        zero(k+1)          <= zero(k);
      end if;
    end process;
  end generate;

  ------------------------------------------------------------------------------
  -- 22 and 23: the angle
  ------------------------------------------------------------------------------
  gen_tables : for n in 0 to c_tables-1 generate
    constant c_table     : t_table := f_table(n * c_table_steps);
    signal all_directions : std_logic_vector(c_steps-1 downto 0);
    signal address        : unsigned(c_table_steps-1 downto 0);
  begin
    all_directions <= direction(c_steps-1) & directions(c_steps-1)(c_steps-2 downto 0);
    address        <= unsigned(all_directions((n+1)*c_table_steps-1 downto n*c_table_steps));

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        angle(n) <= c_table(to_integer(address));
      end if;
    end process;
  end generate;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      half_turn     <= x(c_steps-1)(c_width-1);
      zero(c_steps) <= zero(c_steps-1);

      phase         <= angle(0) + angle(1) + angle(2) + signed'(half_turn & (c_phase_width-2 downto 0 => '0'));
      if zero(c_steps) = '1' then
        phase       <= (others => '0');
      end if;
    end if;
  end process;

end architecture;
