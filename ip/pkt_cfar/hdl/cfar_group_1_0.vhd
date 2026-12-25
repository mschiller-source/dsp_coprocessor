--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   cfar_group_1_0
-- Description: Gives one detection for each group of crossings: the highest one, and of equal ones the
--              first. Counts samples and detections.
--
-- The highest crossing of the group so far is the candidate. A group ends, and its candidate is sent,
--   when a cell is more than i_distance after the candidate, or with i_chain after the latest crossing
--   when a cell is i_longest or more after the first crossing of the group (0: no limit)
--   at the end of the packet
-- So with a distance of 0 every crossing is a detection.
--
-- The decisions about a cell take one clock, as the next one needs them. A comparison of two powers does not fit in there,
-- so it is made before: a cell is compared with the candidate and with the cell before it. Whether that one has become the
-- candidate says which of the two counts. What goes with a candidate is moved in the clocks after that.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_cfar_1_0.all;

entity cfar_group_1_0 is
  generic (
    g_data_width : positive
  );
  port (
    i_clk        : in  std_logic;
    i_reset      : in  std_logic;                                 -- synchronous, active high

    i_distance   : in  unsigned(15 downto 0);
    i_chain      : in  std_logic;
    i_longest    : in  unsigned(15 downto 0);

    i_start      : in  std_logic;                                 -- before the first cell, after o_end
    i_valid      : in  std_logic;                                 -- one cell for each sample
    i_last       : in  std_logic;                                 -- of the packet
    i_crossing   : in  std_logic;
    i_power      : in  unsigned(c_cfar_power_width-1 downto 0);
    i_data       : in  std_logic_vector(g_data_width-1 downto 0); -- goes with the detection

    o_valid      : out std_logic;                                 -- a detection
    o_position   : out unsigned(47 downto 0);                     -- its cell, 0 is the first one of the packet
    o_data       : out std_logic_vector(g_data_width-1 downto 0);
    o_end        : out std_logic;                                 -- one clock, after the last detection
    o_detections : out unsigned(47 downto 0);                     -- from o_end to i_start: of the whole packet
    o_samples    : out unsigned(47 downto 0)
  );
end entity;

architecture rtl of cfar_group_1_0 is

  type t_cell is record
    valid    : std_logic;
    last     : std_logic;
    crossing : std_logic;
    power    : unsigned(c_cfar_power_width-1 downto 0);
    data     : std_logic_vector(g_data_width-1 downto 0);
  end record;
  signal cell_1          : t_cell := (valid => '0', last => '0', crossing => '0', power => (others => '0'), data => (others => '0'));
  signal cell            : t_cell := (valid => '0', last => '0', crossing => '0', power => (others => '0'), data => (others => '0'));
  signal above_before    : std_logic;             -- the power of cell_1 is above that of cell
  signal above_best      : std_logic;             -- that of cell is above that of the candidate

  signal longest_minus_1 : unsigned(15 downto 0);
  signal longest_is_1    : std_logic;
  signal distance_is_0   : std_logic;
  signal limited         : std_logic;

  signal have            : std_logic := '0';      -- there is a candidate
  signal best_power      : unsigned(c_cfar_power_width-1 downto 0);
  signal distance_left   : unsigned(15 downto 0); -- cells until the distance is reached
  signal longest_left    : unsigned(15 downto 0); -- cells until the group is too long
  signal distance_over   : std_logic;             -- distance_left is 0
  signal longest_over    : std_logic;             -- longest_left is 0
  signal group_ends      : std_logic;             -- before this cell
  signal first           : std_logic;             -- this cell starts a group
  signal better          : std_logic;             -- this cell is the new candidate

  signal send            : std_logic := '0';
  signal keep            : std_logic := '0';
  signal finish          : std_logic_vector(1 to 4) := (others => '0');  -- clocks after the last cell

  signal position        : unsigned(47 downto 0) := (others => '0');
  signal position_1      : unsigned(47 downto 0);
  signal data_1          : std_logic_vector(g_data_width-1 downto 0);
  signal best_position   : unsigned(47 downto 0);
  signal best_data       : std_logic_vector(g_data_width-1 downto 0);
  signal detections      : unsigned(47 downto 0) := (others => '0');

begin

  group_ends <= have and (distance_over or (limited and longest_over));
  first      <= cell.crossing and (not have or group_ends);
  better     <= cell.crossing and (not have or group_ends or above_best);

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      longest_minus_1 <= i_longest - 1;
      longest_is_1    <= '1' when i_longest = 1 else '0';
      limited         <= or i_longest;
      distance_is_0   <= nor i_distance;

      cell_1       <= (valid => i_valid, last => i_last, crossing => i_crossing, power => i_power, data => i_data);
      cell         <= cell_1;
      above_before <= '1' when i_power > cell_1.power else '0';
      if cell.valid = '1' and better = '1' then
        above_best <= above_before;
      else
        above_best <= '1' when cell_1.power > best_power else '0';
      end if;

      send   <= '0';
      keep   <= '0';
      finish <= '0' & finish(1 to 3);
      if cell.valid = '1' then
        send          <= group_ends;
        keep          <= better;
        finish(1)     <= cell.last;
        have          <= cell.crossing or (have and not group_ends);
        distance_left <= distance_left - 1;
        distance_over <= '1' when distance_left = 1 else '0';
        longest_left  <= longest_left - 1;
        longest_over  <= '1' when longest_left = 1 else '0';
        if better = '1' then
          best_power    <= cell.power;
        end if;
        if better = '1' or (cell.crossing = '1' and i_chain = '1') then
          distance_left <= i_distance;
          distance_over <= distance_is_0;
        end if;
        if first = '1' then
          longest_left  <= longest_minus_1;
          longest_over  <= longest_is_1;
        end if;
      end if;
      if finish(1) = '1' then
        send <= have;
        have <= '0';
      end if;
      if i_reset = '1' then
        send   <= '0';
        keep   <= '0';
        finish <= (others => '0');
        have   <= '0';
        cell_1.valid <= '0';
        cell.valid   <= '0';
      end if;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      position_1 <= position;
      data_1     <= cell.data;
      if keep = '1' then
        best_position <= position_1;
        best_data     <= data_1;
      end if;
      o_position <= best_position;
      o_data     <= best_data;
      o_valid    <= send and not i_reset;

      if cell.valid = '1' then
        position <= position + 1;
      end if;
      if send = '1' then
        detections <= detections + 1;
      end if;
      if i_start = '1' then
        position   <= (others => '0');
        detections <= (others => '0');
      end if;
    end if;
  end process;

  o_end        <= finish(4);
  o_detections <= detections;
  o_samples    <= position;

end architecture;
