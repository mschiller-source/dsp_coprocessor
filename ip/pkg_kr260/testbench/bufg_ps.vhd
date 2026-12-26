--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   BUFG_PS
-- Description: Simulation only. The buffer for a clock of the processor system
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

entity BUFG_PS is
  port (
    I : in  std_logic;
    O : out std_logic
  );
end entity;

architecture model of BUFG_PS is
begin

  O <= I;

end architecture;
