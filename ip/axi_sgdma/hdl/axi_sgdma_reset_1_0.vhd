--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_reset_1_0
-- Description: The reset that software can give. It ends every packet that is in the router and in the
--              processing blocks, also on a route that hangs.
--
-- It is only for the logic that can hang. The memory port must not lose the end of a burst, a register access
-- needs its answer, and what crosses between the clocks counts on both sides. None of them ever waits for a
-- block, so none of them needs this reset, and the coefficients in the blocks stay. The order is:
--
--   1. o_halt: all channels stop, as they do after an error. They still take what they have asked of the memory.
--   2. When no channel gives words to the router or takes any (i_halted), o_reset_blocks goes high.
--   3. When it has been low again for a while and all channels have stopped completely (i_stopped), it is over.
--
-- Both ways to the other clock are a level that stays until the answer comes, so any ratio of the clocks works.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;

entity axi_sgdma_reset_1_0 is
  generic (
    g_num_channels : positive
  );
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;  -- synchronous, active high. For both see fifo_async.

    i_start        : in  std_logic;  -- one clock. While o_busy is high it does nothing.
    o_busy         : out std_logic;  -- from the next clock until it is over
    o_halt         : out std_logic;  -- all channels stop, and none starts
    i_halted       : in  std_logic_vector(0 to g_num_channels-1);
    i_stopped      : in  std_logic_vector(0 to g_num_channels-1);

    i_clk_flow     : in  std_logic;
    i_reset_flow   : in  std_logic;  -- synchronous, active high
    o_reset_blocks : out std_logic   -- from a register, for all that can hang
  );
end entity;

architecture rtl of axi_sgdma_reset_1_0 is

  type t_state is (s_idle, s_halt, s_reset, s_release);
  signal state        : t_state := s_idle;
  signal all_halted   : std_logic := '0';
  signal all_stopped  : std_logic := '0';
  signal request      : std_logic := '0';
  signal done         : std_logic;

  -- Clocks that the reset lasts, and clocks after it until it is over. It gets to the blocks through some registers,
  -- not in the same clock everywhere, and all of them have to be in reset together.
  constant c_clocks   : positive := 64;
  signal request_flow : std_logic;
  signal done_flow    : std_logic := '0';  -- follows request_flow that much later
  signal count_flow   : natural range 0 to c_clocks-1 := 0;

begin

  o_busy <= '0' when state = s_idle else '1';

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      -- In the clock before it sees o_halt a channel can still start. So what they say counts only from then on.
      all_halted  <= o_halt and (and i_halted);
      all_stopped <= o_halt and (and i_stopped);

      case state is
        when s_idle =>
          o_halt <= i_start;
          state  <= s_halt when i_start = '1' else s_idle;

        when s_halt =>
          if all_halted = '1' and done = '0' then
            request <= '1';
            state   <= s_reset;
          end if;

        when s_reset =>
          if done = '1' then
            request <= '0';
            state   <= s_release;
          end if;

        when s_release =>
          if done = '0' and all_stopped = '1' then
            o_halt <= '0';
            state  <= s_idle;
          end if;
      end case;

      if i_reset = '1' then
        state   <= s_idle;
        o_halt  <= '0';
        request <= '0';
      end if;
    end if;
  end process;

  process (i_clk_flow)
  begin
    if rising_edge(i_clk_flow) then
      o_reset_blocks <= request_flow;
      if request_flow = done_flow then
        count_flow <= 0;
      elsif count_flow = c_clocks-1 then
        done_flow  <= request_flow;
      else
        count_flow <= count_flow + 1;
      end if;
      if i_reset_flow = '1' then
        o_reset_blocks <= '0';
        done_flow      <= '0';
        count_flow     <= 0;
      end if;
    end if;
  end process;

  to_flow : entity dsp_coproc.sync_bits_1_0
    port map (
      i_clk_in  => i_clk,
      i_bits(0) => request,
      i_clk_out => i_clk_flow,
      o_bits(0) => request_flow
    );

  from_flow : entity dsp_coproc.sync_bits_1_0
    port map (
      i_clk_in  => i_clk_flow,
      i_bits(0) => done_flow,
      i_clk_out => i_clk,
      o_bits(0) => done
    );

end architecture;
