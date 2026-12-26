--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   MMCME4_ADV
-- Description: Simulation only. The clock manager of the Zynq UltraScale+, as far as this project uses it: clocks of the
--              right frequency some time after its reset, and LOCKED while they are good.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;

entity MMCME4_ADV is
  generic (
    CLKIN1_PERIOD    : real    := 0.0;  -- ns
    DIVCLK_DIVIDE    : integer := 1;
    CLKFBOUT_MULT_F  : real    := 5.0;
    CLKOUT0_DIVIDE_F : real    := 1.0;
    CLKOUT1_DIVIDE   : integer := 1
  );
  port (
    CLKIN1   : in  std_logic := '0';
    CLKIN2   : in  std_logic := '0';
    CLKINSEL : in  std_logic := '1';
    CLKFBIN  : in  std_logic := '0';
    RST      : in  std_logic := '0';
    PWRDWN   : in  std_logic := '0';
    CDDCREQ  : in  std_logic := '0';
    DADDR    : in  std_logic_vector(6 downto 0) := (others => '0');
    DCLK     : in  std_logic := '0';
    DEN      : in  std_logic := '0';
    DI       : in  std_logic_vector(15 downto 0) := (others => '0');
    DWE      : in  std_logic := '0';
    PSCLK    : in  std_logic := '0';
    PSEN     : in  std_logic := '0';
    PSINCDEC : in  std_logic := '0';
    CLKFBOUT : out std_logic;
    CLKOUT0  : out std_logic;
    CLKOUT1  : out std_logic;
    LOCKED   : out std_logic
  );
end entity;

architecture model of MMCME4_ADV is

  constant c_lock_time : time := 2 us;  -- of the real one: 100 us at the most
  constant c_vco       : real := CLKIN1_PERIOD * real(DIVCLK_DIVIDE) / CLKFBOUT_MULT_F;  -- period in ns

  -- Only the whole period is rounded to the resolution of the simulator, which can be as coarse as 1 ps. A rounded period of the VCO
  -- would add up over the clocks of the VCO in it.
  constant c_period_0  : time := c_vco * CLKOUT0_DIVIDE_F * 1 ns;
  constant c_period_1  : time := c_vco * real(CLKOUT1_DIVIDE) * 1 ns;

  signal clocks        : std_logic_vector(0 to 1) := "00";
  signal locked_i      : std_logic := '0';

begin

  CLKFBOUT <= CLKIN1;
  CLKOUT0  <= clocks(0);
  CLKOUT1  <= clocks(1);
  LOCKED   <= locked_i;

  assert c_vco >= 0.625 and c_vco <= 1.25
    report "the VCO has to run at 800 to 1600 MHz" severity failure;

  -- It locks when its input has run for some time after a reset. When the input stops it loses the lock, and as the real one it only gets
  -- it back after another reset.
  process
  begin
    locked_i <= '0';
    wait until RST = '0' and rising_edge(CLKIN1);
    wait until RST = '1' for c_lock_time;
    if RST = '0' and CLKIN1'last_event < 2.0 * CLKIN1_PERIOD * 1 ns then
      locked_i <= '1';
      while RST = '0' and CLKIN1'last_event < 2.0 * CLKIN1_PERIOD * 1 ns loop
        wait until RST = '1' for CLKIN1_PERIOD * 1 ns;
      end loop;
      locked_i <= '0';
    end if;
    if RST = '0' then
      wait until RST = '1';
    end if;
  end process;

  process
  begin
    wait until RST = '0' and rising_edge(CLKIN1);
    while RST = '0' and CLKIN1'last_event < 2.0 * CLKIN1_PERIOD * 1 ns loop
      clocks(0) <= '1', '0' after c_period_0 / 2;
      wait for c_period_0;
    end loop;
  end process;

  process
  begin
    wait until RST = '0' and rising_edge(CLKIN1);
    while RST = '0' and CLKIN1'last_event < 2.0 * CLKIN1_PERIOD * 1 ns loop
      clocks(1) <= '1', '0' after c_period_1 / 2;
      wait for c_period_1;
    end loop;
  end process;

end architecture;
