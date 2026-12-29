--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   clock_correction_times_1_0
-- Description: The counters S, N and T at a SNAPSHOT, and N and T at each edge of a PPS (one pulse per second), for the registers.
--
-- T counts 40 MHz: every 5th of the 200 MHz clocks. It begins when the FPGA is loaded, and nothing sets it back.
--
-- Each clock looks at the PPS with registers of its own, so N and T are both as exact as their clocks allow. What they see could differ: a
-- pulse can be too short for the slower clock, or come while the clock of the radio stands still. So only the fast clock counts. Its word
-- with T comes some clocks behind the edge that the radio's side has seen, and takes N from there. Without such an edge N is that of
-- some clocks before the word.
--
-- Nothing here goes into reset with the path of the samples: T and the PPS go on without it. A word that is on its way always arrives.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;

entity clock_correction_times_1_0 is
  port (
    i_radio_clk        : in  std_logic;
    i_radio_reset      : in  std_logic;                      -- synchronous, active high. Only for the registers in this clock
    i_dsp_clk          : in  std_logic;                      -- 200 MHz

    i_pps              : in  std_logic;                      -- asynchronous

    -- radio_clk
    i_running          : in  std_logic;                      -- the path of the samples runs
    i_number           : in  std_logic_vector(63 downto 0);  -- N of the raw sample in this clock
    i_snapshot         : in  std_logic;                      -- one clock. Without effect while one is pending
    o_snapshot_pending : out std_logic;
    o_snapshot_s       : out std_logic_vector(63 downto 0);  -- these three change together. S and N are 0 if the path did not run all the time
    o_snapshot_n       : out std_logic_vector(63 downto 0);
    o_snapshot_t       : out std_logic_vector(63 downto 0);
    o_pps_n            : out std_logic_vector(63 downto 0);  -- and these three
    o_pps_t            : out std_logic_vector(63 downto 0);
    o_pps_count        : out std_logic_vector(34 downto 0);  -- number of the edge, and on top of it the 5 ns steps of T, 0 to 4

    -- dsp_clk
    i_count            : in  std_logic_vector(63 downto 0)   -- S
  );
end entity;

architecture rtl of clock_correction_times_1_0 is

  constant c_registers       : positive := 3;    -- for the PPS in each clock, against the time that one needs to settle

  attribute async_reg        : string;

  -- dsp_clk
  signal ticks               : unsigned(63 downto 0) := (others => '0');
  signal fifth               : natural range 0 to 4 := 0;
  signal pps_dsp             : std_logic_vector(1 to c_registers) := (others => '0');
  attribute async_reg of pps_dsp   : signal is "true";
  signal pps_dsp_before      : std_logic := '0';
  signal edge_seen           : std_logic := '0';
  signal edge_ticks          : unsigned(63 downto 0);
  signal edge_fifth          : natural range 0 to 4;
  signal pps_valid           : std_logic := '0';
  signal pps_ready           : std_logic;
  signal pps_word            : std_logic_vector(66 downto 0);
  signal asked               : std_logic;
  signal answer_valid        : std_logic := '0';
  signal answer_ready        : std_logic;
  signal answer              : std_logic_vector(127 downto 0);

  -- radio_clk
  signal ask                 : std_logic := '0';
  signal ask_ready           : std_logic;
  signal pending             : std_logic := '0';
  signal same_path           : std_logic := '0';                    -- the path has been running since the SNAPSHOT
  signal snapshot_number     : std_logic_vector(63 downto 0);
  signal answered            : std_logic;
  signal answer_in           : std_logic_vector(127 downto 0);
  signal pps_radio           : std_logic_vector(1 to c_registers) := (others => '0');
  attribute async_reg of pps_radio : signal is "true";
  signal pps_radio_before    : std_logic := '0';
  -- The edge of the radio's side is at most 8 clocks older than the word from the other side, when that is looked at. 15: older than that, or none yet
  constant c_together        : positive := 10;
  constant c_late            : positive := 8;    -- clocks from an edge to the look at its word, 6 to 10
  signal since_edge          : natural range 0 to 15 := 15;
  signal edge_number         : std_logic_vector(63 downto 0) := (others => '0');
  signal pps_arrived         : std_logic;
  signal pps_arrived_delay   : std_logic_vector(1 to 2) := (others => '0');
  signal pps_in              : std_logic_vector(66 downto 0);
  signal pps_count           : unsigned(31 downto 0) := (others => '0');
  signal pps_part            : std_logic_vector(2 downto 0) := (others => '0');

  -- N some clocks ago, 0 if the path did not run then
  function f_before(number : std_logic_vector; running : std_logic; clocks : positive) return std_logic_vector is
  begin
    if running = '0' or unsigned(number) < clocks then
      return (number'range => '0');
    end if;
    return std_logic_vector(unsigned(number) - clocks);
  end function;

begin

  ------------------------------------------------------------------------------
  -- T, in dsp_clk
  ------------------------------------------------------------------------------
  process (i_dsp_clk)
  begin
    if rising_edge(i_dsp_clk) then
      if fifth = 4 then
        fifth <= 0;
        ticks <= ticks + 1;
      else
        fifth <= fifth + 1;
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- SNAPSHOT. N is that of the write, S and T are those of the moment when the question arrives
  ------------------------------------------------------------------------------
  process (i_radio_clk)
  begin
    if rising_edge(i_radio_clk) then
      if ask_ready = '1' then
        ask <= '0';
      end if;
      if i_running = '0' then
        same_path       <= '0';
      end if;
      if i_snapshot = '1' and pending = '0' then
        ask             <= '1';
        pending         <= '1';
        same_path       <= i_running;
        snapshot_number <= i_number;
      end if;
      if answered = '1' and pending = '1' then  -- and not an answer to a question from before a reset
        pending         <= '0';
        o_snapshot_s    <= answer_in(127 downto 64) when same_path = '1' else (others => '0');
        o_snapshot_n    <= snapshot_number when same_path = '1' else (others => '0');
        o_snapshot_t    <= answer_in(63 downto 0);
      end if;
      if i_radio_reset = '1' then
        pending         <= '0';  -- or no SNAPSHOT would work any more if an answer ever got lost
        o_snapshot_s    <= (others => '0');
        o_snapshot_n    <= (others => '0');
        o_snapshot_t    <= (others => '0');
      end if;
    end if;
  end process;
  o_snapshot_pending <= pending;

  question : entity dsp_coproc.sync_handshake_1_0
    generic map (g_width => 1)
    port map (
      i_clk_in    => i_radio_clk,
      i_reset_in  => '0',
      i_data      => "1",
      i_valid     => ask,
      o_ready     => ask_ready,
      i_clk_out   => i_dsp_clk,
      i_reset_out => '0',
      o_data      => open,
      o_valid     => asked
    );

  process (i_dsp_clk)
  begin
    if rising_edge(i_dsp_clk) then
      if answer_ready = '1' then
        answer_valid <= '0';
      end if;
      if asked = '1' then
        answer_valid <= '1';
        answer       <= i_count & std_logic_vector(ticks);
      end if;
    end if;
  end process;

  answers : entity dsp_coproc.sync_handshake_1_0
    generic map (g_width => answer'length)
    port map (
      i_clk_in    => i_dsp_clk,
      i_reset_in  => '0',
      i_data      => answer,
      i_valid     => answer_valid,
      o_ready     => answer_ready,
      i_clk_out   => i_radio_clk,
      i_reset_out => '0',
      o_data      => answer_in,
      o_valid     => answered
    );

  ------------------------------------------------------------------------------
  -- PPS in dsp_clk. An edge that comes before the last but one is on its way does not count: that takes less than 0.2 us, but for a clock
  -- of the radio that stands still
  ------------------------------------------------------------------------------
  process (i_dsp_clk)
  begin
    if rising_edge(i_dsp_clk) then
      pps_dsp        <= i_pps & pps_dsp(1 to c_registers-1);
      pps_dsp_before <= pps_dsp(c_registers);
      if pps_ready = '1' then
        pps_valid    <= '0';
      end if;
      edge_seen      <= '0';
      if pps_dsp(c_registers) = '1' and pps_dsp_before = '0' and pps_valid = '0' then
        edge_seen    <= '1';
        edge_ticks   <= ticks;
        edge_fifth   <= fifth;
      end if;
      -- Back to the clock in which the first register has taken it
      if edge_seen = '1' then
        pps_valid    <= '1';
        if edge_fifth >= c_registers then
          pps_word   <= std_logic_vector(to_unsigned(edge_fifth - c_registers, 3)) & std_logic_vector(edge_ticks);
        else
          pps_word   <= std_logic_vector(to_unsigned(edge_fifth + 5 - c_registers, 3)) & std_logic_vector(edge_ticks - 1);
        end if;
      end if;
    end if;
  end process;

  pulses : entity dsp_coproc.sync_handshake_1_0
    generic map (g_width => pps_word'length)
    port map (
      i_clk_in    => i_dsp_clk,
      i_reset_in  => '0',
      i_data      => pps_word,
      i_valid     => pps_valid,
      o_ready     => pps_ready,
      i_clk_out   => i_radio_clk,
      i_reset_out => '0',
      o_data      => pps_in,
      o_valid     => pps_arrived
    );

  ------------------------------------------------------------------------------
  -- PPS in radio_clk
  ------------------------------------------------------------------------------
  process (i_radio_clk)
  begin
    if rising_edge(i_radio_clk) then
      pps_radio        <= i_pps & pps_radio(1 to c_registers-1);
      pps_radio_before <= pps_radio(c_registers);
      if since_edge /= 15 then
        since_edge     <= since_edge + 1;
      end if;
      if pps_radio(c_registers) = '1' and pps_radio_before = '0' then
        since_edge     <= 0;
        edge_number    <= f_before(i_number, i_running, c_registers);
      end if;
      if i_running = '0' then
        edge_number    <= (others => '0');  -- also that of an edge before another start
      end if;

      -- The edge is there before the word, but only by a clock in the worst case. So these two are for certainty
      pps_arrived_delay <= pps_arrived & pps_arrived_delay(1);
      if pps_arrived_delay(2) = '1' then
        pps_count      <= pps_count + 1;
        pps_part       <= pps_in(66 downto 64);
        o_pps_t        <= pps_in(63 downto 0);
        o_pps_n        <= edge_number when since_edge < c_together else f_before(i_number, i_running, c_late);
      end if;

      if i_radio_reset = '1' then
        pps_count      <= (others => '0');
        pps_part       <= (others => '0');
        o_pps_t        <= (others => '0');
        o_pps_n        <= (others => '0');
      end if;
    end if;
  end process;
  o_pps_count <= pps_part & std_logic_vector(pps_count);

end architecture;
