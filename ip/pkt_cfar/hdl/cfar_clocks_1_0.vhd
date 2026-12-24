--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   cfar_clocks_1_0
-- Description: The input g_clocks clocks later
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity cfar_clocks_1_0 is
  generic (
    g_width  : positive;
    g_clocks : natural
  );
  port (
    i_clk    : in  std_logic;
    i_data   : in  std_logic_vector(g_width-1 downto 0);
    o_data   : out std_logic_vector(g_width-1 downto 0)
  );
end entity;

architecture rtl of cfar_clocks_1_0 is

  type t_pipe is array (0 to g_clocks) of std_logic_vector(g_width-1 downto 0);
  signal pipe           : t_pipe;
  attribute srl_style   : string;
  attribute srl_style of pipe : signal is "srl_reg";  -- the output of a shift register in LUTs is slow

begin

  pipe(0) <= i_data;
  o_data  <= pipe(g_clocks);

  gen_clocks : for k in 1 to g_clocks generate
    process (i_clk)
    begin
      if rising_edge(i_clk) then
        pipe(k) <= pipe(k-1);
      end if;
    end process;
  end generate;

end architecture;
