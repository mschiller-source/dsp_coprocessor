--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   channelizer_registers_1_0
-- Description: The channelizer with registers for software, on a simple bus as the FPGA images of USRPs have it for
--              additions: 32 bits to write and 64 to read, each at 256 addresses.
--
-- After a reset it is off, and gives nothing. So the radio works as it does without it, up to the full rate of the
-- wide stream. o_on is for the switch between the two ways, which is outside.
--
-- The channelizer is in reset while it is off. The clock of a radio stops and jumps when software chooses another rate,
-- and no counter may keep what that did to it. So choose the rate first, and switch it on after that.
--
--   Write, from g_base on
--     0         bit 0: on. Only change it while there is no stream
--     1         anything: forget which channels were saturated
--     2 + 2*k   the lower 32 bits of the phase step of channel k. Nothing happens before the next one is written
--     3 + 2*k   the upper 16 bits, and all 48 are used from now on
--   Read, from g_base on
--     0         "CHAN", major and minor version with 16 bits each
--     1         bit 0: on, bits 8 and up: channel 0 and up was saturated since the last write to 1
--     2 + 2*k   the phase step of channel k, 48 bits
--     8         wide samples in a block, and samples of all channels in a block, 32 bits each
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_channelizer_1_0.all;

entity channelizer_registers_1_0 is
  generic (
    g_base          : natural  := 96;  -- the first address. It uses 9 of them
    g_block         : positive := 640  -- see channelizer_1_0
  );
  port (
    i_clk           : in  std_logic;
    i_reset         : in  std_logic;   -- synchronous, active high

    i_write         : in  std_logic;
    i_write_address : in  std_logic_vector(7 downto 0);
    i_write_data    : in  std_logic_vector(31 downto 0);
    i_read_address  : in  std_logic_vector(7 downto 0);
    o_read_data     : out std_logic_vector(63 downto 0);  -- a clock later. 0 for the addresses of others

    i_sample        : in  std_logic_vector(31 downto 0);  -- I in the upper half, one in every clock
    i_run           : in  std_logic;
    o_on            : out std_logic;
    o_valid         : out std_logic;
    o_sample        : out std_logic_vector(31 downto 0)
  );
end entity;

architecture rtl of channelizer_registers_1_0 is

  constant c_major       : natural := 1;
  constant c_minor       : natural := 0;
  constant c_count       : positive := c_channels'length;
  constant c_name        : std_logic_vector(31 downto 0) := x"4348414E";  -- "CHAN"

  signal on_register     : std_logic := '0';
  signal steps           : std_logic_vector(48*c_count-1 downto 0) := f_phase_steps;
  type t_lower is array (0 to c_count-1) of std_logic_vector(31 downto 0);
  signal lower           : t_lower := (others => (others => '0'));
  signal was_saturated   : std_logic_vector(c_count-1 downto 0) := (others => '0');

  signal reset           : std_logic := '1';
  signal valid           : std_logic;
  signal channel         : std_logic_vector(1 downto 0);
  signal saturated       : std_logic;

  function f_slowest return positive is
    variable result : positive := 1;
  begin
    for k in c_channels'range loop
      result := maximum(result, c_channels(k).decimation);
    end loop;
    return result;
  end function;

  constant c_period      : positive := g_block*f_slowest;

begin

  assert c_count <= 3 and g_base <= 247 report "there are not enough addresses" severity failure;

  o_on    <= on_register;
  o_valid <= valid;

  process (i_clk)
    variable address : integer range -256 to 255;
  begin
    if rising_edge(i_clk) then
      reset <= i_reset or not on_register;

      if valid = '1' and saturated = '1' then
        was_saturated(to_integer(unsigned(channel))) <= '1';
      end if;

      address := to_integer(unsigned(i_write_address)) - g_base;
      if i_write = '1' then
        if address = 0 then
          on_register   <= i_write_data(0);
        end if;
        if address = 1 then
          was_saturated <= (others => '0');
        end if;
        for k in 0 to c_count-1 loop
          if address = 2 + 2*k then
            lower(k) <= i_write_data;
          end if;
          if address = 3 + 2*k then
            steps(48*k+47 downto 48*k) <= i_write_data(15 downto 0) & lower(k);
          end if;
        end loop;
      end if;

      address     := to_integer(unsigned(i_read_address)) - g_base;
      o_read_data <= (others => '0');
      case address is
        when 0 =>
          o_read_data <= c_name & std_logic_vector(to_unsigned(c_major, 16)) & std_logic_vector(to_unsigned(c_minor, 16));
        when 1 =>
          o_read_data(0)                     <= on_register;
          o_read_data(8+c_count-1 downto 8)  <= was_saturated;
        when 8 =>
          o_read_data <= std_logic_vector(to_unsigned(c_period, 32)) & std_logic_vector(to_unsigned(c_period/c_total_decimation, 32));
        when others =>
          for k in 0 to c_count-1 loop
            if address = 2 + 2*k then
              o_read_data(47 downto 0) <= steps(48*k+47 downto 48*k);
            end if;
          end loop;
      end case;

      if i_reset = '1' then
        on_register   <= '0';
        steps         <= f_phase_steps;
        was_saturated <= (others => '0');
      end if;
    end if;
  end process;

  channels : entity dsp_coproc.channelizer_1_0
    generic map (g_block => g_block)
    port map (
      i_clk         => i_clk,
      i_reset       => reset,
      i_phase_steps => steps,
      i_i           => i_sample(31 downto 16),
      i_q           => i_sample(15 downto 0),
      i_run         => i_run,
      o_valid       => valid,
      o_first       => open,
      o_channel     => channel,
      o_i           => o_sample(31 downto 16),
      o_q           => o_sample(15 downto 0),
      o_saturated   => saturated
    );

end architecture;
