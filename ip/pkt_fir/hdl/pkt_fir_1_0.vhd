--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_fir_1_0
-- Description: Block with a decimating FIR filter with symmetric, real coefficients, the same for I
--              and Q. One result for each D samples, D = 1 to 16, from 2 * g_num_dsps * D taps.
--              Software loads up to 8 sets of coefficients over AXI-Lite, see pkt_fir_regs. A set
--              comes with its decimation, so the header of a packet only chooses the set.
--
-- The first 2 * g_num_dsps results of a packet are dropped, because samples from before the packet
-- would be in them. Samples after the last whole block of D give no result. A packet without any
-- result ends with one empty word with the error flag.
--
-- Settings:
--   0  gain word for I, see pkt_shell
--   1  gain word for Q
--   2  15:0 set
--      23:16 and 47:32 are for software to read, whatever it had there: the decimation of the set, or 0 if the
--      set is not loaded, and g_num_dsps. The set is protected from then on until the last result.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;
use dsp_coproc.pkg_pkt_shell_1_0.all;
use dsp_coproc.pkg_axil_1_0.all;

entity pkt_fir_1_0 is
  generic (
    g_block_id     : natural range 0 to 255;
    g_num_dsps     : positive range 1 to 256 := 32;  -- for I, and as many for Q
    g_num_sets     : positive range 1 to 8 := 8
  );
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;  -- synchronous, active high: of the packets
    i_reset_axil   : in  std_logic;  -- the same for the registers and what software has loaded. Always together with i_reset
    i_axil         : in  t_axil_to_slave;
    o_axil         : out t_axil_from_slave;
    i_in           : in  t_stream;
    o_in_ready     : out std_logic;
    o_out          : out t_stream;
    i_out_ready    : in  std_logic
  );
end entity;

architecture rtl of pkt_fir_1_0 is

  constant c_max_decimation : positive := 16;
  constant c_first_width    : positive := 26;  -- the sum of two samples has 27 bits
  constant c_core_latency   : positive := 34;  -- with 256 DSPs. With 32 it is 31.

  -- What this block writes into word 2 of its settings
  constant c_decimation_low  : natural := 16;
  constant c_decimation_high : natural := 23;
  constant c_num_dsps_low    : natural := 32;
  constant c_num_dsps_high   : natural := 47;
  constant c_write_mask      : t_word_array(0 to 2) := (
    2      => (c_num_dsps_high downto c_num_dsps_low => '1', c_decimation_high downto c_decimation_low => '1', others => '0'),
    others => (others => '0'));

  -- Software side
  signal reset_n           : std_logic;
  signal setup_set         : std_logic_vector(7 downto 0);
  signal setup_decimation  : std_logic_vector(7 downto 0);
  signal setup_shift       : std_logic_vector(7 downto 0);
  signal setup_write       : std_logic;
  signal coefficient       : std_logic_vector(c_coefficient_width-1 downto 0);
  signal coefficient_set   : std_logic_vector(7 downto 0);
  signal coefficient_write : std_logic;
  signal refused           : unsigned(15 downto 0) := (others => '0');
  signal refuse            : std_logic := '0';          -- counted in the next clock

  -- The set that is being loaded, and where its next coefficient goes
  signal loading           : std_logic := '0';
  signal load_set          : unsigned(2 downto 0);
  signal load_decimation   : unsigned(3 downto 0);  -- one less than it is
  signal load_shift        : unsigned(3 downto 0);
  signal load_tap          : unsigned(7 downto 0);
  signal load_phase        : unsigned(3 downto 0);
  signal load_phase_ends   : std_logic;  -- load_phase is load_decimation. Software cannot write in two clocks in a row.

  -- What belongs to each set
  type t_numbers is array (0 to 7) of unsigned(3 downto 0);
  signal decimations       : t_numbers;
  signal shifts            : t_numbers;
  signal loaded            : std_logic_vector(7 downto 0) := (others => '0');

  signal write             : std_logic := '0';
  signal write_set         : unsigned(2 downto 0);
  signal write_tap         : unsigned(7 downto 0);
  signal write_phase       : unsigned(3 downto 0);
  signal write_data        : signed(c_coefficient_width-1 downto 0);

  -- Stream side
  signal settings          : t_word_array(0 to 2);
  signal settings_valid    : std_logic;
  signal settings_taken    : std_logic_vector(0 to 2);
  signal settings_word     : t_word;                    -- the one that goes by
  signal passing_set       : unsigned(2 downto 0);      -- in the settings that go by in this clock
  signal passing_ok        : std_logic;                 -- they do, and the set can be used
  signal write_word        : t_word_array(0 to 2);
  signal set               : unsigned(2 downto 0);
  signal set_ok            : std_logic := '0';          -- passing_ok of this packet
  signal in_use            : std_logic;
  signal decimation        : unsigned(3 downto 0);
  signal shift             : unsigned(3 downto 0);
  signal start             : std_logic;
  signal valid             : std_logic;
  signal last              : std_logic;
  signal in_i              : signed(c_first_width-1 downto 0);
  signal in_q              : signed(c_first_width-1 downto 0);
  signal result_valid      : std_logic;
  signal result_last       : std_logic;
  signal result_error      : std_logic;
  signal result_i          : signed(c_data_width-1 downto 0);
  signal result_q          : signed(c_data_width-1 downto 0);
  signal result_saturated  : std_logic;

begin

  ------------------------------------------------------------------------------
  -- Software side
  ------------------------------------------------------------------------------
  reset_n <= not i_reset_axil;

  registers : entity dsp_coproc.pkt_fir_regs_1_0
    port map (
      aclk                  => i_clk,
      areset_n              => reset_n,
      awvalid               => i_axil.awvalid,
      awready               => o_axil.awready,
      awaddr                => i_axil.awaddr(4 downto 2),
      awprot                => "000",
      wvalid                => i_axil.wvalid,
      wready                => o_axil.wready,
      wdata                 => i_axil.wdata,
      wstrb                 => i_axil.wstrb,
      bvalid                => o_axil.bvalid,
      bready                => i_axil.bready,
      bresp                 => o_axil.bresp,
      arvalid               => i_axil.arvalid,
      arready               => o_axil.arready,
      araddr                => i_axil.araddr(4 downto 2),
      arprot                => "000",
      rvalid                => o_axil.rvalid,
      rready                => i_axil.rready,
      rdata                 => o_axil.rdata,
      rresp                 => o_axil.rresp,
      info_num_dsps_i       => std_logic_vector(to_unsigned(g_num_dsps, 9)),
      info_num_sets_i       => std_logic_vector(to_unsigned(g_num_sets, 4)),
      info_max_decimation_i => std_logic_vector(to_unsigned(c_max_decimation, 5)),
      status_active_i       => in_use,
      status_set_i          => std_logic_vector(set),
      status_loaded_i       => loaded,
      setup_set_o           => setup_set,
      setup_decimation_o    => setup_decimation,
      setup_shift_o         => setup_shift,
      setup_wr_o            => setup_write,
      coefficient_value_o   => coefficient,
      coefficient_set_o     => coefficient_set,
      coefficient_wr_o      => coefficient_write,
      refused_count_i       => std_logic_vector(refused)
    );

  -- From the settings to the last result, or until the packet is refused. The header has the decimation of the set by then,
  -- so the set must not change.
  in_use <= settings_valid and set_ok;

  -- A set is loaded or not, nothing in between, and only a loaded one can be in use. So coefficients need
  -- no check of that: the set that is being loaded is not loaded.
  process (i_clk)
    variable new_set : unsigned(2 downto 0);
  begin
    if rising_edge(i_clk) then
      refuse      <= '0';
      if refuse = '1' then
        refused   <= refused + 1;
      end if;
      write       <= '0';
      write_set   <= load_set;
      write_tap   <= load_tap;
      write_phase <= load_phase;
      write_data  <= signed(coefficient);
      load_phase_ends <= '1' when load_phase = load_decimation else '0';

      if setup_write = '1' then
        new_set         := unsigned(setup_set(2 downto 0));
        loading         <= '0';
        load_set        <= new_set;
        load_decimation <= resize(unsigned(setup_decimation) - 1, 4);
        load_shift      <= unsigned(setup_shift(3 downto 0));
        load_tap        <= (others => '0');
        load_phase      <= (others => '0');
        if unsigned(setup_set) >= g_num_sets or unsigned(setup_decimation) = 0
          or unsigned(setup_decimation) > c_max_decimation or unsigned(setup_shift) > 15
          or (in_use = '1' and new_set = set) or (passing_ok = '1' and new_set = passing_set) then
          refuse <= '1';
        else
          loading                     <= '1';
          loaded(to_integer(new_set)) <= '0';
        end if;

      elsif coefficient_write = '1' then
        if loading = '0' or unsigned(coefficient_set) /= load_set then
          loading <= '0';
          refuse  <= '1';
        else
          write <= '1';
          if load_phase_ends = '0' then
            load_phase <= load_phase + 1;
          else
            load_phase <= (others => '0');
            load_tap   <= load_tap + 1;
            if load_tap = g_num_dsps - 1 then
              loading                          <= '0';
              loaded(to_integer(load_set))      <= '1';
              decimations(to_integer(load_set)) <= load_decimation;
              shifts(to_integer(load_set))      <= load_shift;
            end if;
          end if;
        end if;
      end if;

      if i_reset_axil = '1' then
        loading <= '0';
        loaded  <= (others => '0');
        refused <= (others => '0');
        refuse  <= '0';
        write   <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Stream side
  ------------------------------------------------------------------------------
  -- Software gets the decimation that the set had back with the header, 0 if it was not loaded, and the number of DSPs
  process (all)
  begin
    passing_set <= (others => '0');
    passing_ok  <= '0';
    write_word  <= (others => (others => '0'));
    write_word(2)(c_num_dsps_high downto c_num_dsps_low) <=
      std_logic_vector(to_unsigned(g_num_dsps, c_num_dsps_high - c_num_dsps_low + 1));
    if settings_taken(2) = '1' then
      passing_set <= unsigned(settings_word(2 downto 0));
      if unsigned(settings_word(15 downto 0)) < g_num_sets and loaded(to_integer(unsigned(settings_word(2 downto 0)))) = '1' then
        passing_ok <= '1';
        write_word(2)(c_decimation_high downto c_decimation_low) <= std_logic_vector(
          resize(decimations(to_integer(unsigned(settings_word(2 downto 0)))), c_decimation_high - c_decimation_low + 1) + 1);
      end if;
    end if;
  end process;

  set <= unsigned(settings(2)(2 downto 0));

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if settings_taken(2) = '1' then
        set_ok <= passing_ok;
      end if;
      if i_reset = '1' then
        set_ok <= '0';
      end if;
      decimation <= decimations(to_integer(set));
      shift      <= shifts(to_integer(set));
    end if;
  end process;

  shell : entity dsp_coproc.pkt_shell_1_0
    generic map (
      g_block_id        => g_block_id,
      g_settings_words  => 3,
      g_separate_gains  => true,
      g_core_latency    => c_core_latency,
      g_first_width     => c_first_width,
      g_result_width    => c_data_width,
      g_result_headroom => 1
    )
    port map (
      i_clk            => i_clk,
      i_reset          => i_reset,
      i_in_1           => i_in,
      o_in_1_ready     => o_in_ready,
      o_in_2_ready     => open,
      o_out_1          => o_out,
      i_out_1_ready    => i_out_ready,
      o_out_2          => open,
      o_settings       => settings,
      o_settings_valid => settings_valid,
      i_settings_ok    => set_ok,
      o_settings_taken => settings_taken,
      o_settings_word  => settings_word,
      i_write_data     => write_word,
      i_write_mask     => c_write_mask,
      o_active         => open,
      o_start          => start,
      o_valid          => valid,
      o_last           => last,
      o_first_i        => in_i,
      o_first_q        => in_q,
      o_second_i       => open,
      o_second_q       => open,
      o_room           => open,
      i_valid          => result_valid,
      i_last           => result_last,
      i_result_i       => result_i,
      i_result_q       => result_q,
      i_saturated      => result_saturated,
      i_error          => result_error
    );

  core : entity dsp_coproc.fir_core_1_0
    generic map (g_num_dsps => g_num_dsps)
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      i_write       => write,
      i_write_set   => write_set,
      i_write_tap   => write_tap,
      i_write_phase => write_phase,
      i_write_data  => write_data,
      i_set         => set,
      i_decimation  => decimation,
      i_shift       => shift,
      i_start       => start,
      i_valid       => valid,
      i_last        => last,
      i_i           => in_i,
      i_q           => in_q,
      o_valid       => result_valid,
      o_last        => result_last,
      o_error       => result_error,
      o_i           => result_i,
      o_q           => result_q,
      o_saturated   => result_saturated
    );

end architecture;
