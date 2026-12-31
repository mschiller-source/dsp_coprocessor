--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   BUFGCE
-- Description: Simulation only. A clock buffer with an enable: it takes a new one only while its input is low, so there is no pulse that is too short
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

entity BUFGCE is
  port (
    I  : in  std_logic;
    CE : in  std_logic;
    O  : out std_logic
  );
end entity;

architecture model of BUFGCE is

  signal taken : std_logic := '0';

begin

  taken <= CE when I = '0';
  O     <= I and taken;

end architecture;
