--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   clock_correction_registers_1_0
-- Description: The registers of clock_correction, and what follows from them: when the path of the samples starts, and with
--              which steps. All in the clock of the radio.
--
-- The settings are what the path uses, or will use from its next start on. They are not always what is in the registers:
--   - correction off: the steps of the oscillators count as soon as the upper half of one is written
--   - correction on: they and the step of the resampler wait for APPLY, or for the moment when it is switched on
--
-- Every change of the settings goes to the other clock as one word. While the path stands still nothing else is necessary, as a
-- start waits until all words have arrived. While it runs, the c_mark-th sample after the word gets a mark, and the word counts from
-- there on. So it only depends on the number of the sample at the write from where on it is used, and not on what the crossing takes.
-- The next word waits for so long that the sample with the mark must have left the FIFO, or that would have overflowed.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_channelizer_1_0.all;
use dsp_coproc.pkg_resampler_1_0.all;

entity clock_correction_registers_1_0 is
  generic (
    g_channelizer_base : natural  := 96;   -- the first of 9 addresses
    g_base             : natural  := 112;  -- the first of 12
    g_period           : positive := 7680; -- wide samples in a block
    g_samples          : positive := 3840; -- samples of all channels in a block
    g_power_saving     : boolean  := true  -- false: it is not there
  );
  port (
    i_clk              : in  std_logic;
    i_reset            : in  std_logic;                      -- synchronous, active high

    i_write            : in  std_logic;
    i_write_address    : in  std_logic_vector(7 downto 0);
    i_write_data       : in  std_logic_vector(31 downto 0);
    i_read_address     : in  std_logic_vector(7 downto 0);
    o_read_data        : out std_logic_vector(63 downto 0);  -- a clock later. 0 for the addresses of others

    i_run              : in  std_logic;                      -- somebody takes samples
    o_on               : out std_logic;                      -- the channelizer
    o_correct          : out std_logic;                      -- the correction
    o_power_saving     : out std_logic;                      -- a part of the settings, too

    -- The path of the samples
    o_reset_path       : out std_logic;                      -- it has to go into reset, or to stay there
    i_path_reset       : in  std_logic;                      -- it is in reset
    o_running          : out std_logic;                      -- the sample in this clock goes in
    o_mark             : out std_logic;                      -- the last word of the settings counts from the sample in this clock on

    -- Settings: they stay until they are taken
    o_settings_valid   : out std_logic;
    i_settings_ready   : in  std_logic;                      -- the word before has arrived
    o_settings_correct : out std_logic;
    o_settings_step    : out std_logic_vector(63 downto 0);
    o_settings_phase   : out std_logic_vector(48*c_channels'length-1 downto 0);

    -- An APPLY has happened
    i_changed          : in  std_logic;
    i_change_step      : in  std_logic_vector(63 downto 0);
    i_change_number    : in  std_logic_vector(63 downto 0);
    i_change_whole     : in  std_logic_vector(63 downto 0);
    i_change_fraction  : in  std_logic_vector(55 downto 0);

    -- For the status
    i_fault            : in  std_logic;                      -- as long as it lasts
    i_saturated        : in  std_logic_vector(c_channels'length-1 downto 0);  -- one clock: a sample of this channel was too large
    i_step_saturated   : in  std_logic;                      -- one clock: the resampler had a result that was too large

    -- Counters, see clock_correction_times
    o_snapshot         : out std_logic;
    i_snapshot_pending : in  std_logic;
    i_snapshot_s       : in  std_logic_vector(63 downto 0);
    i_snapshot_n       : in  std_logic_vector(63 downto 0);
    i_snapshot_t       : in  std_logic_vector(63 downto 0);
    i_pps_n            : in  std_logic_vector(63 downto 0);
    i_pps_t            : in  std_logic_vector(63 downto 0);
    i_pps_count        : in  std_logic_vector(34 downto 0)
  );
end entity;

architecture rtl of clock_correction_registers_1_0 is

  constant c_count           : positive := c_channels'length;
  constant c_channelizer     : std_logic_vector(63 downto 0) := x"4348414E" & x"0001" & x"0001";  -- "CHAN", version 1.1
  constant c_name            : std_logic_vector(63 downto 0) := x"434C4B43" & x"0001" & x"0001";  -- "CLKC", version 1.1

  constant c_one             : unsigned(63 downto 0) := x"0100000000000000";
  constant c_limit           : unsigned(63 downto 0) := x"00000346DC5D6388";  -- 50 ppm of it, rounded down

  signal on_register         : std_logic := '0';
  signal correct             : std_logic := '0';
  signal power_saving        : std_logic := '0';
  signal power_saving_there  : std_logic;
  subtype t_steps is std_logic_vector(48*c_count-1 downto 0);
  signal steps               : t_steps := f_phase_steps;
  type t_lower is array (0 to c_count-1) of std_logic_vector(31 downto 0);
  signal lower               : t_lower := (others => (others => '0'));
  signal was_saturated       : std_logic_vector(c_count-1 downto 0) := (others => '0');

  signal step                : std_logic_vector(63 downto 0) := (others => '0');  -- 0 is not allowed: somebody has to write one
  signal allowed             : std_logic;
  signal pending             : std_logic := '0';
  signal step_refused        : std_logic := '0';
  signal step_saturated      : std_logic := '0';
  signal switch_refused      : std_logic := '0';
  signal apply_refused       : std_logic := '0';
  signal starts              : unsigned(15 downto 0) := (others => '0');

  -- These belong together
  signal changes             : unsigned(31 downto 0) := (others => '0');
  signal step_in_use         : std_logic_vector(63 downto 0) := std_logic_vector(c_one);
  signal change_number       : std_logic_vector(63 downto 0) := (others => '0');
  signal change_whole        : std_logic_vector(63 downto 0) := (others => '0');
  signal change_fraction     : std_logic_vector(55 downto 0) := (others => '0');

  signal settings_step       : std_logic_vector(63 downto 0) := std_logic_vector(c_one);
  signal settings_phase      : t_steps := f_phase_steps;
  signal unsent              : std_logic := '1';  -- the settings have changed since the last word
  signal send                : std_logic;

  signal starting            : std_logic := '0';  -- until the path can come out of its reset
  signal running             : std_logic;
  signal was_running         : std_logic := '0';

  -- Samples since a word was sent, 0: none is on its way. The FIFO has room for 64
  constant c_mark            : positive := 16;
  signal since_word          : unsigned(6 downto 0) := (others => '0');

begin

  assert c_count <= 3 and g_channelizer_base <= 247 and g_base <= 244 and (g_base >= g_channelizer_base + 9 or g_channelizer_base >= g_base + 12)
    report "there are not enough addresses" severity failure;

  o_on               <= on_register;
  o_correct          <= correct;
  o_power_saving     <= power_saving;
  o_settings_correct <= correct;
  o_settings_step    <= settings_step;
  o_settings_phase   <= settings_phase;

  power_saving_there <= '1' when g_power_saving else '0';
  allowed            <= '1' when unsigned(step) >= c_one - c_limit and unsigned(step) <= c_one + c_limit else '0';

  o_reset_path       <= starting or not on_register;
  running            <= on_register and not starting and not i_path_reset;
  o_running          <= running;

  send               <= unsent and i_settings_ready when since_word = 0 else '0';
  o_settings_valid   <= send;
  o_mark             <= i_settings_ready when since_word = c_mark else '0';

  o_snapshot         <= '1' when i_write = '1' and unsigned(i_write_address) = g_base + 4 else '0';

  process (i_clk)
    variable address     : integer range -256 to 255;
    variable new_steps   : t_steps;
    variable new_correct : std_logic;
    variable new_step    : std_logic_vector(63 downto 0);
    variable possible    : boolean;
    variable take        : boolean;  -- there are new settings
    variable begins      : boolean;  -- the registers show the beginning of a path,
    variable begins_with : std_logic_vector(63 downto 0);  -- which has this step
  begin
    if rising_edge(i_clk) then
      new_steps   := steps;
      new_correct := correct;
      new_step    := settings_step;
      take        := false;
      begins      := false;
      begins_with := settings_step;

      --------------------------------------------------------------------------
      -- The path
      --------------------------------------------------------------------------
      was_running <= running;
      if running = '1' and was_running = '0' then
        starts <= starts + 1;
        begins := true;
      end if;

      if starting = '1' and unsent = '0' and i_settings_ready = '1' then
        starting <= '0';
      end if;

      if send = '1' then
        unsent <= '0';
      end if;
      if running = '0' then
        since_word <= (others => '0');
      elsif send = '1' or (since_word /= 0 and (since_word /= c_mark or i_settings_ready = '1')) then
        since_word <= since_word + 1;
      end if;

      -- Without an APPLY that waits for it, this is the answer to one from before the channelizer was switched off, or from before a reset
      if i_changed = '1' and pending = '1' then
        pending         <= '0';
        changes         <= changes + 1;
        step_in_use     <= i_change_step;
        change_number   <= i_change_number;
        change_whole    <= i_change_whole;
        change_fraction <= i_change_fraction;
      end if;

      --------------------------------------------------------------------------
      -- Write
      --------------------------------------------------------------------------
      was_saturated  <= was_saturated or i_saturated;
      step_saturated <= step_saturated or i_step_saturated;

      address := to_integer(unsigned(i_write_address)) - g_channelizer_base;
      if i_write = '1' then
        if address = 0 then
          on_register <= i_write_data(0);
          if i_write_data(0) = '0' then
            pending  <= '0';
          elsif on_register = '0' then
            starting <= '1';
          end if;
        end if;
        if address = 1 then
          was_saturated <= (others => '0');
        end if;
        for k in 0 to c_count-1 loop
          if address = 2 + 2*k then
            lower(k) <= i_write_data;
          end if;
          if address = 3 + 2*k then
            new_steps(48*k+47 downto 48*k) := i_write_data(15 downto 0) & lower(k);
            take := correct = '0';
          end if;
        end loop;
      end if;

      address := to_integer(unsigned(i_write_address)) - g_base;
      if i_write = '1' then
        case address is
          when 0 =>
            if i_write_data(0) /= correct or i_write_data(1) /= power_saving then
              possible := i_run = '0' and (g_power_saving or i_write_data(1) = '0');
              if not possible then
                switch_refused <= '1';
              end if;
              if i_write_data(0) = '1' and allowed = '0' then
                step_refused <= '1';
              end if;
              if possible and (i_write_data(0) = '0' or allowed = '1') then
                new_correct  := i_write_data(0);
                power_saving <= i_write_data(1) and power_saving_there;
                new_step     := step when new_correct = '1' else std_logic_vector(c_one);
                take         := true;
                begins       := true;
                begins_with  := new_step;
                pending      <= '0';
                starting     <= on_register;
              end if;
            end if;
          when 1 =>
            step(31 downto 0)  <= i_write_data;
          when 2 =>
            step(63 downto 32) <= i_write_data;
          when 3 =>
            if correct = '1' then
              if pending = '1' then
                apply_refused <= '1';
              elsif allowed = '0' then
                step_refused  <= '1';
              else
                new_step := step;
                take     := true;
                pending  <= running;
                if on_register = '0' then
                  begins      := true;
                  begins_with := new_step;
                end if;
              end if;
            end if;
          when 5 =>
            step_refused   <= '0';
            step_saturated <= '0';
            switch_refused <= '0';
            apply_refused  <= '0';
          when others => null;
        end case;
      end if;

      steps   <= new_steps;
      correct <= new_correct;
      if take then
        settings_step  <= new_step;
        settings_phase <= new_steps;
        unsent         <= '1';
        -- No sample has gone in yet, so the path uses them from its first one on
        if running = '0' then
          starting     <= on_register;
        end if;
      end if;
      if begins then
        changes         <= (others => '0');
        step_in_use     <= begins_with;
        change_number   <= (others => '0');
        change_whole    <= std_logic_vector(to_unsigned(c_samples_before, 64)) when new_correct = '1' else (others => '0');
        change_fraction <= (others => '0');
      end if;

      if i_reset = '1' then
        on_register     <= '0';
        correct         <= '0';
        power_saving    <= '0';
        steps           <= f_phase_steps;
        was_saturated   <= (others => '0');
        step            <= (others => '0');
        pending         <= '0';
        step_refused    <= '0';
        step_saturated  <= '0';
        switch_refused  <= '0';
        apply_refused   <= '0';
        starts          <= (others => '0');
        changes         <= (others => '0');
        step_in_use     <= std_logic_vector(c_one);
        change_number   <= (others => '0');
        change_whole    <= (others => '0');
        change_fraction <= (others => '0');
        settings_step   <= std_logic_vector(c_one);
        settings_phase  <= f_phase_steps;
        unsent          <= '1';
        starting        <= '0';
        was_running     <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Read
  ------------------------------------------------------------------------------
  process (i_clk)
    variable address : integer range -256 to 255;
  begin
    if rising_edge(i_clk) then
      o_read_data <= (others => '0');

      address := to_integer(unsigned(i_read_address)) - g_channelizer_base;
      case address is
        when 0 =>
          o_read_data <= c_channelizer;
        when 1 =>
          o_read_data(0)                    <= on_register;
          o_read_data(8+c_count-1 downto 8) <= was_saturated;
        when 8 =>
          o_read_data <= std_logic_vector(to_unsigned(g_period, 32)) & std_logic_vector(to_unsigned(g_samples, 32));
        when others =>
          for k in 0 to c_count-1 loop
            if address = 2 + 2*k then
              o_read_data(47 downto 0) <= steps(48*k+47 downto 48*k);
            end if;
          end loop;
      end case;

      address := to_integer(unsigned(i_read_address)) - g_base;
      case address is
        when 0  => o_read_data <= c_name;
        when 1  => o_read_data <= std_logic_vector(changes) & std_logic_vector(starts) & "000000" & power_saving_there & power_saving & apply_refused
                                  & i_snapshot_pending & switch_refused & step_saturated & i_fault & step_refused & pending & correct;
        when 2  => o_read_data <= step_in_use;
        when 3  => o_read_data <= change_number;
        when 4  => o_read_data <= change_whole;
        when 5  => o_read_data <= x"00" & change_fraction;
        when 6  => o_read_data <= i_snapshot_s;
        when 7  => o_read_data <= i_snapshot_n;
        when 8  => o_read_data <= i_snapshot_t;
        when 9  => o_read_data <= i_pps_n;
        when 10 => o_read_data <= i_pps_t;
        when 11 => o_read_data(34 downto 0) <= i_pps_count;
        when others => null;
      end case;
    end if;
  end process;

end architecture;
