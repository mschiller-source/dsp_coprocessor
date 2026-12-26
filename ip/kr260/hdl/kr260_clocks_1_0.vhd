--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   kr260_clocks_1_0
-- Description: Makes the two clocks of the coprocessor from the 100 MHz of the processor system, and their
--              resets. The resets begin at once when the clocks are not good, and end with their clock.
--
-- Software can stop or change the 100 MHz while this runs: the driver that loads the bitstream sets this clock
-- when the fabric runs already. The clock manager loses its lock then, and only gets it back after a reset of its own.
-- So it is reset again and again until it has locked.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_kr260_1_0.all;

entity kr260_clocks_1_0 is
  generic (
    g_retry_log2 : positive := 15  -- clocks of 100 MHz from one reset of the clock manager to the next. It locks within 100 us.
  );
  port (
    i_pl_clk     : in  std_logic;  -- 100 MHz, directly from the processor system
    o_clk        : out std_logic;  -- 327.27 MHz
    o_reset      : out std_logic;  -- synchronous, active high
    o_clk_flow   : out std_logic;  -- 450 MHz
    o_reset_flow : out std_logic
  );
end entity;

architecture rtl of kr260_clocks_1_0 is

  signal clk_ref        : std_logic;
  signal since_reset    : unsigned(g_retry_log2-1 downto 0) := (others => '0');
  signal reset_mmcm     : std_logic := '1';
  signal locked         : std_logic;
  signal locked_ref     : std_logic_vector(1 downto 0) := "00";

  signal feedback       : std_logic;
  signal feedback_bufg  : std_logic;
  signal clk_mmcm       : std_logic;
  signal clk_flow_mmcm  : std_logic;
  signal clk            : std_logic;
  signal clk_flow       : std_logic;

  signal reset_shift      : std_logic_vector(7 downto 0) := (others => '1');
  signal reset_flow_shift : std_logic_vector(7 downto 0) := (others => '1');

  attribute async_reg   : string;
  attribute async_reg of locked_ref       : signal is "true";
  attribute async_reg of reset_shift      : signal is "true";
  attribute async_reg of reset_flow_shift : signal is "true";

begin

  o_clk        <= clk;
  o_clk_flow   <= clk_flow;
  o_reset      <= reset_shift(reset_shift'high);
  o_reset_flow <= reset_flow_shift(reset_flow_shift'high);

  bufg_ref : component BUFG_PS
    port map (I => i_pl_clk, O => clk_ref);

  process (clk_ref)
  begin
    if rising_edge(clk_ref) then
      locked_ref  <= locked_ref(0) & locked;
      since_reset <= since_reset + 1 when locked_ref(1) = '0' else (others => '0');
      -- The first clocks after the start are such a reset too
      reset_mmcm  <= '1' when locked_ref(1) = '0' and since_reset < 16 else '0';
    end if;
  end process;

  -- The VCO runs at 1350 MHz. Only CLKOUT0 can divide by a fraction.
  mmcm : component MMCME4_ADV
    generic map (
      CLKIN1_PERIOD    => 10.0,
      CLKFBOUT_MULT_F  => 13.5,
      CLKOUT0_DIVIDE_F => 4.125,
      CLKOUT1_DIVIDE   => 3
    )
    port map (
      CLKIN1   => clk_ref,
      CLKFBIN  => feedback_bufg,
      CLKFBOUT => feedback,
      CLKOUT0  => clk_mmcm,
      CLKOUT1  => clk_flow_mmcm,
      LOCKED   => locked,
      RST      => reset_mmcm
    );

  bufg_feedback : component BUFG
    port map (I => feedback, O => feedback_bufg);

  bufg_clk : component BUFG
    port map (I => clk_mmcm, O => clk);

  bufg_clk_flow : component BUFG
    port map (I => clk_flow_mmcm, O => clk_flow);

  process (clk, locked)
  begin
    if locked = '0' then
      reset_shift <= (others => '1');
    elsif rising_edge(clk) then
      reset_shift <= reset_shift(reset_shift'high-1 downto 0) & '0';
    end if;
  end process;

  process (clk_flow, locked)
  begin
    if locked = '0' then
      reset_flow_shift <= (others => '1');
    elsif rising_edge(clk_flow) then
      reset_flow_shift <= reset_flow_shift(reset_flow_shift'high-1 downto 0) & '0';
    end if;
  end process;

end architecture;
