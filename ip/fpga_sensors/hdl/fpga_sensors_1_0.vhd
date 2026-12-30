--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fpga_sensors_1_0
-- Description: Temperature and voltages of a 7 series FPGA, measured by its XADC, for the simple bus that the FPGA images of USRPs
--              have for additions. The XADC itself is outside, with its DRP (UG480) connected to this.
--
-- Every g_period clocks it reads 12 registers of the XADC, one after the other: a round. All of them go to the clock of the radio as
-- one word, at the end of the g_period, so no value there is ever from another round than those next to it.
--
--   Read, from g_base on
--     0         "SENS", major and minor version with 16 bits each
--     1         now: VCCBRAM, VCCAUX, VCCINT and, in bits 15:0, the temperature, with 16 bits each as the XADC has them
--     2         the highest since the XADC was reset
--     3         the lowest
--     4         bits 31:0: how often there were new values. 0: none yet, and the others mean nothing
--
-- An answer has no address with it. So if one is missing, or if there was one too many, nobody knows what the next ones belong to. A
-- round only counts if all was right in it and in the one before it. The XADC gives no answer if it is reset during a read, and a late one
-- while somebody uses it with JTAG.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;

entity fpga_sensors_1_0 is
  generic (
    g_base         : natural  := 136;       -- the first of 5 addresses
    g_period       : positive := 1_000_000  -- clocks of i_clk from one round to the next: 10 ms with 100 MHz
  );
  port (
    -- The DRP of the XADC. DWE has to be 0
    i_clk          : in  std_logic;                      -- DCLK. It always runs
    o_enable       : out std_logic;                      -- DEN
    o_address      : out std_logic_vector(6 downto 0);   -- DADDR
    i_data         : in  std_logic_vector(15 downto 0);  -- DO
    i_ready        : in  std_logic;                      -- DRDY

    i_radio_clk    : in  std_logic;                      -- it can stop
    i_radio_reset  : in  std_logic;                      -- synchronous, active high
    i_read_address : in  std_logic_vector(7 downto 0);
    o_read_data    : out std_logic_vector(63 downto 0)   -- a clock later. 0 for the addresses of others
  );
end entity;

architecture rtl of fpga_sensors_1_0 is

  constant c_name     : std_logic_vector(63 downto 0) := x"53454E53" & x"0001" & x"0000";  -- "SENS", version 1.0

  -- Those of now come first: then no lowest or highest value can be older than the one of now
  type t_addresses is array (natural range <>) of std_logic_vector(7 downto 0);
  constant c_addresses : t_addresses := (x"00", x"01", x"02", x"06",   -- temperature, VCCINT, VCCAUX, VCCBRAM
                                         x"20", x"21", x"22", x"23",   -- the highest
                                         x"24", x"25", x"26", x"27");  -- the lowest
  constant c_width    : positive := 16*c_addresses'length;

  -- s_ask: the XADC takes the address. s_pause: DRDY has to be low again before the next one
  type t_state is (s_wait, s_ask, s_answer, s_pause);
  signal state        : t_state := s_wait;
  -- There is no reset. The clock can be wild before its MMCM is locked, and could leave a one-hot code that is no state, for good. Two bits always are one,
  -- and from each of them, and from any value of the counters, it comes back to s_wait.
  attribute fsm_encoding : string;
  attribute fsm_encoding of state : signal is "sequential";
  signal number       : natural range c_addresses'range := 0;
  signal values       : std_logic_vector(c_width-1 downto 0) := (others => '0');

  signal timer        : natural range 0 to g_period-1 := g_period-1;
  -- UG480 allows no other access before the answer. But if the XADC was reset there will be none, so in the 8th period of waiting a new round begins.
  constant c_patience : positive := 8;
  signal patience     : natural range 0 to c_patience-1 := c_patience-1;

  signal wrong        : std_logic := '1';  -- something in this round. At first there is none
  signal good_before  : std_logic := '0';  -- all was right in the round before it
  signal send         : std_logic := '0';

  signal arrived      : std_logic_vector(c_width-1 downto 0);
  signal is_new       : std_logic;
  signal count        : unsigned(31 downto 0) := (others => '0');

begin

  assert g_base <= 251 report "there are not enough addresses" severity failure;
  assert g_period >= 200 report "this is too short for a round" severity failure;

  o_enable  <= '1' when state = s_ask else '0';
  o_address <= c_addresses(number)(o_address'range);

  process (i_clk)
    variable good : std_logic;
  begin
    if rising_edge(i_clk) then
      send <= '0';

      if state /= s_answer then
        patience <= c_patience-1;
      end if;
      case state is
        when s_wait => null;
        when s_ask =>
          state <= s_answer;
        when s_answer =>
          if i_ready = '1' then
            values <= i_data & values(c_width-1 downto 16);
            -- These are no values, but what is there after a reset of the XADC until it has measured. In bits 3:0 can be anything.
            if i_data(15 downto 4) = x"000" or i_data(15 downto 4) = x"FFF" then
              wrong <= '1';
            end if;
            if number = c_addresses'high then
              state  <= s_wait;
            else
              number <= number + 1;
              state  <= s_pause;
            end if;
          end if;
        when s_pause =>
          state <= s_ask;
      end case;

      if i_ready = '1' and state /= s_answer then
        wrong <= '1';
      end if;

      if timer /= 0 then
        timer <= timer - 1;
      else
        timer <= g_period-1;
        if state = s_answer and patience /= 0 then
          patience    <= patience - 1;
        elsif state = s_wait or state = s_answer then
          good        := '1' when state = s_wait and i_ready = '0' and wrong = '0' else '0';
          send        <= good and good_before;  -- values stays as it is for at least another clock
          good_before <= good;
          wrong       <= '0';
          number      <= 0;
          state       <= s_pause;
        end if;
      end if;
    end if;
  end process;

  -- If the clock of the radio stands still it is not ready, and the round is dropped
  to_radio : entity dsp_coproc.sync_handshake_1_0
    generic map (g_width => c_width)
    port map (
      i_clk_in    => i_clk,
      i_reset_in  => '0',
      i_data      => values,
      i_valid     => send,
      o_ready     => open,
      i_clk_out   => i_radio_clk,
      i_reset_out => i_radio_reset,
      o_data      => arrived,
      o_valid     => is_new
    );

  process (i_radio_clk)
  begin
    if rising_edge(i_radio_clk) then
      if is_new = '1' then
        count <= count + 1;
      end if;
      if i_radio_reset = '1' then
        count <= (others => '0');
      end if;

      o_read_data <= (others => '0');
      case to_integer(unsigned(i_read_address)) - g_base is
        when 0      => o_read_data <= c_name;
        when 1      => o_read_data <= arrived(63 downto 0);
        when 2      => o_read_data <= arrived(127 downto 64);
        when 3      => o_read_data <= arrived(191 downto 128);
        when 4      => o_read_data(31 downto 0) <= std_logic_vector(count);
        when others => null;
      end case;
    end if;
  end process;

end architecture;
