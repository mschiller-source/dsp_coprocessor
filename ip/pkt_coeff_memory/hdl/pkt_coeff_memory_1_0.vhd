--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_coeff_memory_1_0
-- Description: Block that gives each sample a coefficient from memory. The first output is the input
--              unchanged, the second one the coefficients, sample for sample. The memory holds
--              several sets; the header chooses one, and after how many samples it starts again.
--              Software loads the sets over AXI-Lite, see pkt_coeff_memory_regs.
--
-- Settings:
--   0  gain word, see pkt_shell, for the coefficients. With a gain of 1 the 18 bits of a coefficient
--      are the top of the 32 bits on the second output.
--   1  15:0 set, 47:32 block length: 1 to the size of a set. The first sample of a packet gets
--      coefficient 0, and so does every one that is a multiple of the block length after it.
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

entity pkt_coeff_memory_1_0 is
  generic (
    g_block_id      : natural range 0 to 255;
    g_num_sets      : positive := 4;
    g_set_size_log2 : positive range 2 to 15 := 13;
    g_ram_style     : string   := "ultra"
  );
  port (
    i_clk           : in  std_logic;
    i_reset         : in  std_logic;  -- synchronous, active high: of the packets
    i_reset_axil    : in  std_logic;  -- the same for the registers and what software has loaded. Always together with i_reset
    i_axil          : in  t_axil_to_slave;
    o_axil          : out t_axil_from_slave;
    i_in            : in  t_stream;
    o_in_ready      : out std_logic;
    o_out_1         : out t_stream;
    i_out_1_ready   : in  std_logic;
    o_out_2         : out t_stream;
    i_out_2_ready   : in  std_logic
  );
end entity;

architecture rtl of pkt_coeff_memory_1_0 is

  -- Two coefficients of 18 + 18 bits in each word, the size of an UltraRAM word
  constant c_word_log2    : positive := g_set_size_log2 - 1;
  constant c_half_width   : positive := 2 * c_coefficient_width;
  constant c_byte_width   : positive := 9;
  constant c_half_bytes   : positive := c_half_width / c_byte_width;
  constant c_words        : positive := g_num_sets * 2**c_word_log2;
  function f_log2(number : positive) return natural is  -- rounded up
  begin
    for bits in 0 to 30 loop
      if 2**bits >= number then
        return bits;
      end if;
    end loop;
    return 31;
  end function;
  constant c_address_log2 : positive := f_log2(c_words);
  constant c_latency      : positive := 7;

  type t_ram is array (0 to 2**c_address_log2-1) of std_logic_vector(2*c_half_width-1 downto 0);
  attribute ram_style     : string;

  -- Writing
  signal reset_n          : std_logic;
  signal address          : unsigned(23 downto 0) := (others => '0');
  signal new_address      : std_logic_vector(23 downto 0);
  signal address_write    : std_logic;
  signal data_i           : std_logic_vector(c_coefficient_width-1 downto 0);
  signal data_q           : std_logic_vector(c_coefficient_width-1 downto 0);
  signal data_write       : std_logic;
  signal refused          : unsigned(15 downto 0) := (others => '0');
  signal write_enable     : std_logic_vector(2*c_half_bytes-1 downto 0) := (others => '0');
  signal write_word       : unsigned(c_address_log2-1 downto 0);
  signal write_data       : std_logic_vector(2*c_half_width-1 downto 0);

  -- Reading
  signal settings         : t_word_array(0 to 1);
  signal settings_ok      : std_logic;
  signal set              : unsigned(15 downto 0);
  signal block_length     : unsigned(15 downto 0);
  signal active           : std_logic;
  signal start            : std_logic;
  signal valid            : std_logic;
  signal last             : std_logic;
  signal index            : unsigned(15 downto 0);
  signal last_index       : unsigned(15 downto 0);  -- of the block. The settings are there long before the first sample.
  signal read_word        : unsigned(c_address_log2-1 downto 0) := (others => '0');
  type t_read_pipe is array (2 to 5) of std_logic_vector(2*c_half_width-1 downto 0);
  signal read_data        : t_read_pipe;
  -- Several UltraRAMs in a row pass a word on, and that takes most of a clock. So Vivado needs all of read_data for
  -- the registers in them, and this one must stay outside.
  signal read_data_5      : std_logic_vector(2*c_half_width-1 downto 0);
  attribute dont_touch    : string;
  attribute dont_touch of read_data_5 : signal is "true";
  signal upper_half       : std_logic_vector(1 to 6);
  signal coefficient      : std_logic_vector(c_half_width-1 downto 0);
  signal valid_delay      : std_logic_vector(1 to c_latency) := (others => '0');
  signal last_delay       : std_logic_vector(1 to c_latency);

begin

  ------------------------------------------------------------------------------
  -- Software side
  ------------------------------------------------------------------------------
  reset_n <= not i_reset_axil;

  registers : entity dsp_coproc.pkt_coeff_memory_regs_1_0
    port map (
      aclk            => i_clk,
      areset_n        => reset_n,
      awvalid         => i_axil.awvalid,
      awready         => o_axil.awready,
      awaddr          => i_axil.awaddr(4 downto 2),
      awprot          => "000",
      wvalid          => i_axil.wvalid,
      wready          => o_axil.wready,
      wdata           => i_axil.wdata,
      wstrb           => i_axil.wstrb,
      bvalid          => o_axil.bvalid,
      bready          => i_axil.bready,
      bresp           => o_axil.bresp,
      arvalid         => i_axil.arvalid,
      arready         => o_axil.arready,
      araddr          => i_axil.araddr(4 downto 2),
      arprot          => "000",
      rvalid          => o_axil.rvalid,
      rready          => i_axil.rready,
      rdata           => o_axil.rdata,
      rresp           => o_axil.rresp,
      info_num_sets_i => std_logic_vector(to_unsigned(g_num_sets, 16)),
      info_set_size_i => std_logic_vector(to_unsigned(2**g_set_size_log2, 16)),
      status_active_i => active,
      status_set_i    => std_logic_vector(set),
      address_index_i => std_logic_vector(address),
      address_index_o => new_address,
      address_wr_o    => address_write,
      data_i_value_o  => data_i,
      data_q_value_o  => data_q,
      data_q_wr_o     => data_write,
      refused_count_i => std_logic_vector(refused)
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      write_enable <= (others => '0');
      write_word   <= address(c_address_log2 downto 1);
      write_data   <= data_q & data_i & data_q & data_i;
      if address_write = '1' then
        address <= unsigned(new_address);
      elsif data_write = '1' then
        address <= address + 1;
        if address >= 2 * c_words
          or (active = '1' and resize(address(23 downto g_set_size_log2), 16) = set) then
          refused <= refused + 1;
        elsif address(0) = '1' then
          write_enable(2*c_half_bytes-1 downto c_half_bytes) <= (others => '1');
        else
          write_enable(c_half_bytes-1 downto 0) <= (others => '1');
        end if;
      end if;
      if i_reset_axil = '1' then
        address      <= (others => '0');
        refused      <= (others => '0');
        write_enable <= (others => '0');
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Memory
  ------------------------------------------------------------------------------
  process (i_clk)
    -- Not a signal: large ones make a simulation slow. Zeros are what an UltraRAM starts with.
    variable ram : t_ram := (others => (others => '0'));
    attribute ram_style of ram : variable is g_ram_style;
  begin
    if rising_edge(i_clk) then
      read_data(2) <= ram(to_integer(read_word));
      read_data(3) <= read_data(2);
      read_data(4) <= read_data(3);
      read_data(5) <= read_data(4);
      for k in write_enable'range loop
        if write_enable(k) = '1' then
          ram(to_integer(write_word))((k + 1)*c_byte_width-1 downto k*c_byte_width) :=
            write_data((k + 1)*c_byte_width-1 downto k*c_byte_width);
        end if;
      end loop;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Stream side
  ------------------------------------------------------------------------------
  set          <= unsigned(settings(1)(15 downto 0));
  block_length <= unsigned(settings(1)(47 downto 32));
  settings_ok  <= '1' when set < g_num_sets and block_length >= 1 and block_length <= 2**g_set_size_log2 else '0';

  shell : entity dsp_coproc.pkt_shell_1_0
    generic map (
      g_block_id       => g_block_id,
      g_settings_words => 2,
      g_two_outputs    => true,
      g_core_latency   => c_latency,
      g_result_width   => c_coefficient_width
    )
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      i_in_1        => i_in,
      o_in_1_ready  => o_in_ready,
      o_in_2_ready  => open,
      o_out_1       => o_out_1,
      i_out_1_ready => i_out_1_ready,
      o_out_2       => o_out_2,
      i_out_2_ready => i_out_2_ready,
      o_settings    => settings,
      i_settings_ok => settings_ok,
      o_room        => open,
      o_active      => active,
      o_start       => start,
      o_valid       => valid,
      o_last        => last,
      o_first_i     => open,
      o_first_q     => open,
      o_second_i    => open,
      o_second_q    => open,
      i_valid       => valid_delay(c_latency),
      i_last        => last_delay(c_latency),
      i_result_i    => signed(coefficient(c_coefficient_width-1 downto 0)),
      i_result_q    => signed(coefficient(c_half_width-1 downto c_coefficient_width))
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      last_index <= block_length - 1;
      if start = '1' then
        index <= (others => '0');
      elsif valid = '1' then
        index <= (others => '0') when index = last_index else index + 1;
      end if;

      if valid = '1' then
        read_word <= resize(set & index(g_set_size_log2-1 downto 1), c_address_log2);
      end if;
      upper_half  <= index(0) & upper_half(1 to 5);
      read_data_5 <= read_data(5);
      coefficient <= read_data_5(2*c_half_width-1 downto c_half_width) when upper_half(6) = '1'
                     else read_data_5(c_half_width-1 downto 0);
      valid_delay <= valid & valid_delay(1 to c_latency-1);
      last_delay  <= last & last_delay(1 to c_latency-1);

      if i_reset = '1' then
        valid_delay <= (others => '0');
      end if;
    end if;
  end process;

end architecture;
