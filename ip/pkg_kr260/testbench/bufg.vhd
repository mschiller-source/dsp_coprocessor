--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   BUFG
-- Description: Simulation only. A clock buffer
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

entity BUFG is
  port (
    I : in  std_logic;
    O : out std_logic
  );
end entity;

architecture model of BUFG is
begin

  O <= I;

end architecture;
