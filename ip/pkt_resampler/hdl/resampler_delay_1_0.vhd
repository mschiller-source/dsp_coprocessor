--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   resampler_delay_1_0
-- Description: Delays a signal by a fixed number of clocks, also by none. Without a reset, so that it becomes shift
--              registers in LUTs.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity resampler_delay_1_0 is
  generic (
    g_width  : positive;
    g_clocks : natural
  );
  port (
    i_clk    : in  std_logic;
    i_data   : in  signed(g_width-1 downto 0);
    o_data   : out signed(g_width-1 downto 0)
  );
end entity;

architecture rtl of resampler_delay_1_0 is
begin

  gen_delay : if g_clocks = 0 generate
    o_data <= i_data;
  else generate
    type t_line is array (1 to g_clocks) of signed(g_width-1 downto 0);
    signal line : t_line;
  begin
    process (i_clk)
    begin
      if rising_edge(i_clk) then
        for k in 1 to g_clocks loop
          if k = 1 then
            line(k) <= i_data;
          else
            line(k) <= line(k-1);
          end if;
        end loop;
      end if;
    end process;
    o_data <= line(g_clocks);
  end generate;

end architecture;
