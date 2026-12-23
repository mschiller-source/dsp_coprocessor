--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fft_reorder_1_0
-- Description: Takes the results of the FFT in bit reversed order and gives them in the order of their
--              frequency, starting with 0 or with the most negative one. Can give a part of each frame.
--
-- The memory has room for g_buffers frames of the largest size, or as many more that are smaller. A
-- frame is read when all of it is there. The unit that starts the frames must make sure that there is
-- room for each: the results do not wait.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_pkt_shell_1_0.all;
use dsp_coproc.pkg_fft_1_0.all;

entity fft_reorder_1_0 is
  generic (
    g_max_log2         : positive;
    g_buffers          : positive
  );
  port (
    i_clk              : in  std_logic;
    i_reset            : in  std_logic;  -- synchronous, active high
    i_start            : in  std_logic;  -- before the first sample of a packet
    i_settings         : in  t_fft_settings;

    i_sample           : in  t_fft_sample;

    -- The number of the last frame of the packet, counted from 0, as soon as it is known. That must be
    -- before its last result arrives here.
    i_last_frame       : in  unsigned(15 downto 0);
    i_last_frame_known : in  std_logic;
    o_frame_read       : out std_logic;  -- one clock for each frame: its memory is free again

    -- Results still come for c_fft_read_latency clocks after i_room goes low
    i_room             : in  std_logic;
    o_sample           : out t_fft_sample;
    o_last             : out std_logic   -- of the packet
  );
end entity;

architecture rtl of fft_reorder_1_0 is

  constant c_words        : positive := g_buffers * 2**g_max_log2;
  constant c_address_bits : positive := g_max_log2 + 3;
  constant c_read_latency : positive := 4;

  subtype t_ram_word is std_logic_vector(2*c_data_width-1 downto 0);
  type t_ram is array (0 to c_words-1) of t_ram_word;
  attribute ram_style     : string;

  subtype t_index is unsigned(g_max_log2-1 downto 0);
  subtype t_address is unsigned(c_address_bits-1 downto 0);

  signal size             : unsigned(g_max_log2 downto 0);
  signal size_last        : t_index;
  signal half             : t_index;    -- the bit that starts at the most negative frequency, or 0
  signal reverse_shift    : unsigned(3 downto 0);
  signal first            : t_index;
  signal last             : t_index;
  signal base_last        : t_address;  -- the address of the last frame in the memory

  signal write_index      : t_index := (others => '0');
  signal write_base       : t_address := (others => '0');
  signal write_enable     : std_logic := '0';
  signal write_address    : t_address;
  signal write_data       : t_ram_word;
  signal write_done       : std_logic_vector(1 to 2) := (others => '0');
  signal frames_written   : unsigned(15 downto 0) := (others => '0');

  signal frames_read      : unsigned(15 downto 0) := (others => '0');
  signal read_index       : t_index := (others => '0');
  signal read_base        : t_address := (others => '0');
  signal read_address     : t_address;
  signal read_valid       : std_logic_vector(0 to c_read_latency) := (others => '0');
  signal read_last        : std_logic_vector(0 to c_read_latency);
  type t_read_data is array (1 to c_read_latency) of t_ram_word;
  signal read_data        : t_read_data;

  function f_reverse(index : t_index) return t_index is
    variable result : t_index;
  begin
    for k in index'range loop
      result(k) := index(index'high - k);
    end loop;
    return result;
  end function;

begin

  assert g_buffers <= 8 report "g_buffers is too large" severity failure;

  -- Settings do not change in a packet, and are here some clocks before its first sample
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      size          <= shift_left(to_unsigned(1, g_max_log2 + 1), to_integer(i_settings.size_log2));
      size_last     <= resize(size - 1, g_max_log2);
      half          <= (others => '0');
      if i_settings.output_centered = '1' then
        half        <= size(g_max_log2 downto 1);
      end if;
      reverse_shift <= to_unsigned(g_max_log2, 4) - i_settings.size_log2;
      first         <= i_settings.first(g_max_log2-1 downto 0);
      last          <= resize(i_settings.first + i_settings.count - 1, g_max_log2);
      base_last     <= to_unsigned(c_words, c_address_bits) - size;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Writing
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      write_enable  <= i_sample.valid;
      write_address <= write_base or resize(shift_right(f_reverse(write_index), to_integer(reverse_shift)), c_address_bits);
      write_data    <= std_logic_vector(i_sample.q) & std_logic_vector(i_sample.i);
      write_done    <= '0' & write_done(1);
      if i_sample.valid = '1' then
        write_index <= write_index + 1;
        if write_index = size_last then
          write_index   <= (others => '0');
          write_done(1) <= '1';
          write_base    <= write_base + size;
          if write_base = base_last then
            write_base  <= (others => '0');
          end if;
        end if;
      end if;
      if write_done(2) = '1' then
        frames_written <= frames_written + 1;
      end if;
      if i_reset = '1' or i_start = '1' then
        write_enable   <= '0';
        write_done     <= (others => '0');
        write_index    <= (others => '0');
        write_base     <= (others => '0');
        frames_written <= (others => '0');
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Reading
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      o_frame_read  <= '0';
      read_address  <= read_base or resize(read_index xor half, c_address_bits);
      read_valid    <= '0' & read_valid(0 to c_read_latency-1);
      read_last     <= '0' & read_last(0 to c_read_latency-1);
      if i_room = '1' and frames_read /= frames_written then
        read_valid(0) <= '1';
        read_index    <= read_index + 1;
        if read_index = last then
          read_index   <= first;
          o_frame_read <= '1';
          frames_read  <= frames_read + 1;
          read_base    <= read_base + size;
          if read_base = base_last then
            read_base  <= (others => '0');
          end if;
          if i_last_frame_known = '1' and frames_read = i_last_frame then
            read_last(0) <= '1';
          end if;
        end if;
      end if;
      if frames_read = 0 and frames_written = 0 then
        read_index <= first;
      end if;
      if i_reset = '1' or i_start = '1' then
        read_valid  <= (others => '0');
        read_base   <= (others => '0');
        frames_read <= (others => '0');
      end if;
    end if;
  end process;

  process (i_clk)
    variable ram : t_ram;  -- not a signal: large ones make a simulation slow
    attribute ram_style of ram : variable is "ultra";
  begin
    if rising_edge(i_clk) then
      read_data(1) <= ram(to_integer(read_address));
      for k in 2 to c_read_latency loop
        read_data(k) <= read_data(k-1);
      end loop;
      if write_enable = '1' then
        ram(to_integer(write_address)) := write_data;
      end if;
    end if;
  end process;

  o_sample.valid <= read_valid(c_read_latency);
  o_sample.i     <= signed(read_data(c_read_latency)(c_data_width-1 downto 0));
  o_sample.q     <= signed(read_data(c_read_latency)(2*c_data_width-1 downto c_data_width));
  o_last         <= read_last(c_read_latency);

end architecture;
