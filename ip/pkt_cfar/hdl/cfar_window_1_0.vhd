--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   cfar_window_1_0
-- Description: The power of each cell under test, the sum of the powers of the averaging cells before
--              and after it, and how many of them there are in the packet. All exact.
--
-- The input is a row of cells: the samples of the packet, and behind the last one as many empty cells
-- (i_present low) as there are cells after the cell under test. Four delay lines in a row give the
-- cells that enter and leave the two windows when a new cell comes in:
--
--   new cell --> i_cells_after --> i_guard_after --> i_guard_before + 1 --> i_cells_before
--            |                 |                 |                      |                  |
--         enters             leaves            cell                  enters             leaves
--        the window        the window          under               the window         the window
--          after             after              test                 before             before
--
-- One sum has both windows. A cell that is not there counts as 0, on its way in and on its way out.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_cfar_1_0.all;

entity cfar_window_1_0 is
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;            -- synchronous, active high

    i_cells_before : in  unsigned(8 downto 0);
    i_cells_after  : in  unsigned(8 downto 0);
    i_guard_before : in  unsigned(3 downto 0);
    i_guard_after  : in  unsigned(3 downto 0);

    i_start        : in  std_logic;            -- before the first cell, when all results of the last packet are out
    i_valid        : in  std_logic;
    i_present      : in  std_logic;            -- the cell is a sample
    i_i            : in  signed(c_cfar_data_width-1 downto 0);
    i_q            : in  signed(c_cfar_data_width-1 downto 0);

    -- One for each sample, c_window_latency clocks after the last cell that it needs
    o_valid        : out std_logic;
    o_power        : out unsigned(c_cfar_power_width-1 downto 0);
    o_sum          : out unsigned(c_cfar_sum_width-1 downto 0);
    o_count        : out unsigned(9 downto 0)
  );
end entity;

architecture rtl of cfar_window_1_0 is

  -- Clocks after i_valid
  constant c_new           : positive := c_power_latency;
  constant c_after_leaves  : positive := c_new + c_cells_latency;
  constant c_test          : positive := c_after_leaves + c_cells_latency;
  constant c_before_enters : positive := c_test + c_cells_latency;
  constant c_before_leaves : positive := c_before_enters + c_cells_latency;
  constant c_change        : positive := c_before_leaves + 3;
  signal valid             : std_logic_vector(0 to c_window_latency);
  signal valid_delay       : std_logic_vector(1 to c_window_latency) := (others => '0');

  -- The power of a cell, and on top a bit that says that the cell is there
  subtype t_cell is std_logic_vector(c_cfar_power_width downto 0);
  signal power             : unsigned(c_cfar_power_width-1 downto 0);
  signal present           : std_logic_vector(0 downto 0);
  signal new_cell          : t_cell;
  signal new_cell_late     : t_cell;           -- in the clock of after_leaves
  signal after_leaves      : t_cell;
  signal test              : t_cell;
  signal test_late         : t_cell;           -- in the clock of the sum
  signal before_enters     : t_cell;
  signal before_enters_late : t_cell;          -- in the clock of before_leaves
  signal before_leaves     : t_cell;

  -- A clock later. What comes from a block RAM is too late for a subtraction in the same clock.
  signal after_plus        : t_cell;
  signal after_minus       : t_cell;
  signal before_plus       : t_cell;
  signal before_minus      : t_cell;

  signal guard_before      : unsigned(3 downto 0);

  -- What a new cell changes: the count is in the upper bits, and the sum in the lower ones
  constant c_change_width  : positive := c_cfar_power_width + 1;
  subtype t_change is std_logic_vector(c_change_width+1 downto 0);
  signal change_after      : t_change;
  attribute shreg_extract  : string;
  attribute shreg_extract of change_after : signal is "no";  -- the way into a shift register is too slow for its subtraction
  signal change_after_late : t_change;         -- in the clock of change_before
  signal change_before     : t_change;
  signal change_sum        : signed(c_change_width downto 0);
  signal change_count      : signed(2 downto 0);
  signal sum               : unsigned(c_cfar_sum_width-1 downto 0) := (others => '0');
  signal count             : unsigned(9 downto 0) := (others => '0');

  function f_change(enters : t_cell; leaves : t_cell) return t_change is
    variable plus        : unsigned(c_change_width-1 downto 0) := (others => '0');
    variable minus       : unsigned(c_change_width-1 downto 0) := (others => '0');
    variable count_plus  : unsigned(1 downto 0) := '0' & enters(enters'high);
    variable count_minus : unsigned(1 downto 0) := '0' & leaves(leaves'high);
  begin
    if enters(enters'high) = '1' then
      plus(c_cfar_power_width-1 downto 0) := unsigned(enters(c_cfar_power_width-1 downto 0));
    end if;
    if leaves(leaves'high) = '1' then
      minus(c_cfar_power_width-1 downto 0) := unsigned(leaves(c_cfar_power_width-1 downto 0));
    end if;
    return std_logic_vector(count_plus - count_minus) & std_logic_vector(plus - minus);
  end function;

  function f_sum(change : t_change) return signed is
  begin
    return resize(signed(change(c_change_width-1 downto 0)), c_change_width + 1);
  end function;

  function f_count(change : t_change) return signed is
  begin
    return resize(signed(change(t_change'high downto c_change_width)), 3);
  end function;

begin

  assert c_window_latency = c_change + 1 report "c_window_latency is wrong" severity failure;

  valid <= i_valid & valid_delay;
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      valid_delay <= valid(0 to c_window_latency-1);
      if i_reset = '1' then
        valid_delay <= (others => '0');
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Powers
  ------------------------------------------------------------------------------
  power_of_cell : entity dsp_coproc.cfar_power_1_0
    port map (i_clk => i_clk, i_i => i_i, i_q => i_q, o_power => power);
  wait_for_power : entity dsp_coproc.cfar_clocks_1_0
    generic map (g_width => 1, g_clocks => c_power_latency)
    port map (i_clk => i_clk, i_data(0) => i_present, o_data => present);
  new_cell <= present & std_logic_vector(power);

  line_after : entity dsp_coproc.cfar_cells_1_0
    generic map (g_width => t_cell'length, g_depth_log2 => 9, g_ram_style => "block")
    port map (i_clk => i_clk, i_start => i_start, i_cells => i_cells_after,
              i_valid => valid(c_new), i_data => new_cell, o_data => after_leaves);

  line_guard_after : entity dsp_coproc.cfar_cells_1_0
    generic map (g_width => t_cell'length, g_depth_log2 => 4, g_ram_style => "distributed")
    port map (i_clk => i_clk, i_start => i_start, i_cells => i_guard_after,
              i_valid => valid(c_after_leaves), i_data => after_leaves, o_data => test);

  guard_before <= i_guard_before + 1;
  line_guard_before : entity dsp_coproc.cfar_cells_1_0
    generic map (g_width => t_cell'length, g_depth_log2 => 4, g_ram_style => "distributed")
    port map (i_clk => i_clk, i_start => i_start, i_cells => guard_before,
              i_valid => valid(c_test), i_data => test, o_data => before_enters);

  line_before : entity dsp_coproc.cfar_cells_1_0
    generic map (g_width => t_cell'length, g_depth_log2 => 9, g_ram_style => "block")
    port map (i_clk => i_clk, i_start => i_start, i_cells => i_cells_before,
              i_valid => valid(c_before_enters), i_data => before_enters, o_data => before_leaves);

  ------------------------------------------------------------------------------
  -- Sum and count
  ------------------------------------------------------------------------------
  wait_new : entity dsp_coproc.cfar_clocks_1_0
    generic map (g_width => t_cell'length, g_clocks => c_cells_latency)
    port map (i_clk => i_clk, i_data => new_cell, o_data => new_cell_late);
  wait_before_enters : entity dsp_coproc.cfar_clocks_1_0
    generic map (g_width => t_cell'length, g_clocks => c_cells_latency)
    port map (i_clk => i_clk, i_data => before_enters, o_data => before_enters_late);
  wait_change_after : entity dsp_coproc.cfar_clocks_1_0
    generic map (g_width => t_change'length, g_clocks => c_before_leaves - c_after_leaves)
    port map (i_clk => i_clk, i_data => change_after, o_data => change_after_late);
  wait_test : entity dsp_coproc.cfar_clocks_1_0
    generic map (g_width => t_cell'length, g_clocks => c_window_latency - c_test)
    port map (i_clk => i_clk, i_data => test, o_data => test_late);

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      after_plus    <= new_cell_late;
      after_minus   <= after_leaves;
      before_plus   <= before_enters_late;
      before_minus  <= before_leaves;
      change_after  <= f_change(after_plus, after_minus);
      change_before <= f_change(before_plus, before_minus);
      change_sum    <= f_sum(change_after_late) + f_sum(change_before);
      change_count  <= f_count(change_after_late) + f_count(change_before);
      if valid(c_change) = '1' then
        sum   <= unsigned(signed(sum) + change_sum);
        count <= unsigned(signed(count) + change_count);
      end if;
      if i_start = '1' then
        sum   <= (others => '0');
        count <= (others => '0');
      end if;
    end if;
  end process;

  o_valid <= valid(c_window_latency) and test_late(t_cell'high);
  o_power <= unsigned(test_late(c_cfar_power_width-1 downto 0));
  o_sum   <= sum;
  o_count <= count;

end architecture;
