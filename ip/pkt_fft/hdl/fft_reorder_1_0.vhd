--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fft_reorder_1_0
-- Description: Takes the results of the FFT in bit reversed order and gives them in the order of their
--              frequency, starting with 0 or with the most negative one. Can give a part of each frame.
--              For an inverse transform it exchanges I and Q. That is in front of the memory, because the
--              output of the UltraRAM is slow.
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
    i_clear            : in  std_logic;  -- synchronous, active high: at a reset, and before a packet
    i_settings         : in  t_fft_settings;

    i_sample           : in  t_fft_sample;

    -- The number of frames in the packet, as soon as it is known. That must be before the last result
    -- arrives here.
    i_num_frames       : in  unsigned(15 downto 0);
    i_num_frames_known : in  std_logic;
    o_frame_read       : out std_logic;  -- one clock for each frame: its memory is free again

    -- Results still come for 6 clocks after i_room goes low
    i_room             : in  std_logic;
    o_sample           : out t_fft_sample;
    o_last             : out std_logic   -- of the packet
  );
end entity;

architecture rtl of fft_reorder_1_0 is

  constant c_words        : positive := g_buffers * 2**g_max_log2;
  constant c_address_bits : positive := g_max_log2 + 3;
  constant c_read_latency : positive := 6;

  subtype t_ram_word is std_logic_vector(2*c_data_width-1 downto 0);
  type t_ram is array (0 to c_words-1) of t_ram_word;
  attribute ram_style     : string;

  subtype t_index is unsigned(g_max_log2-1 downto 0);
  subtype t_address is unsigned(c_address_bits-1 downto 0);
  subtype t_base is unsigned(c_address_bits-1 downto 3);     -- of a frame: they have at least 8 words
  subtype t_frame_count is unsigned(g_max_log2 downto 0);    -- up to g_buffers * 2**(g_max_log2-3)

  signal clear            : std_logic := '1';
  attribute keep          : string;
  attribute keep of clear : signal is "true";  -- or synthesis makes one register of the copies in all units
  signal inverse          : std_logic;
  signal size             : unsigned(g_max_log2 downto 0);
  signal half             : t_index;    -- the bit that starts at the most negative frequency, or 0
  signal first            : t_index;
  signal count_less_2     : signed(g_max_log2 downto 0);
  signal base_before_last : t_base;     -- the address of the last frame but one in the memory

  -- The index counts in steps that make its reverse the address in the frame, for each size.
  -- The last index and the last base are found one step before, and are in a register when they are needed.
  signal write_step       : t_index;
  signal write_index      : t_index := (others => '0');
  signal write_before_last : t_index;                        -- the last index but one
  signal write_at_last    : std_logic := '0';                -- write_index is the last one of a frame
  signal write_base       : t_base := (others => '0');
  signal write_base_last  : std_logic := '0';                -- write_base is the last one in the memory
  signal write_enable     : std_logic := '0';
  signal write_address    : t_address;
  signal write_data       : t_ram_word;
  signal write_done       : std_logic := '0';

  signal waiting          : t_frame_count := (others => '0');  -- frames that are written and not read
  signal available        : std_logic := '0';                -- there is at least one
  signal read             : std_logic;
  signal read_done        : std_logic;                       -- the last one of a frame
  signal frames_read      : unsigned(15 downto 0) := (others => '0');
  signal read_index       : t_index := (others => '0');
  signal reads_left       : signed(g_max_log2 downto 0);     -- after the next one, less 1
  signal read_base        : t_base := (others => '0');
  signal read_base_last   : std_logic := '0';
  signal read_address     : t_address;
  signal read_valid       : std_logic_vector(0 to c_read_latency) := (others => '0');
  signal read_last        : std_logic_vector(0 to c_read_latency);
  type t_read_data is array (1 to c_read_latency-1) of t_ram_word;
  signal read_data        : t_read_data;
  -- The others go into the UltraRAMs. This one must not: it is on the way from them to the logic.
  signal read_word        : t_ram_word;
  attribute keep of read_word : signal is "true";

  function f_reverse(index : t_index) return t_index is
    variable result : t_index;
  begin
    for k in index'range loop
      result(k) := index(index'high - k);
    end loop;
    return result;
  end function;

begin

  assert g_buffers >= 2 and g_buffers <= 8 report "g_buffers is out of range" severity failure;

  -- Settings do not change in a packet, and are here some clocks before its first sample
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      clear             <= i_clear;
      inverse           <= i_settings.inverse;
      size              <= shift_left(to_unsigned(1, g_max_log2 + 1), to_integer(i_settings.size_log2));
      half              <= (others => '0');
      if i_settings.output_centered = '1' then
        half            <= size(g_max_log2 downto 1);
      end if;
      first             <= i_settings.first(g_max_log2-1 downto 0);
      count_less_2      <= signed(i_settings.count(g_max_log2 downto 0)) - 2;
      base_before_last  <= to_unsigned(c_words / 8, t_base'length) - size(g_max_log2 downto 2);
      for k in t_index'range loop
        write_step(k)   <= size(g_max_log2 - k);
      end loop;
      write_before_last <= 0 - shift_left(write_step, 1);
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Writing
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      write_enable    <= i_sample.valid;
      write_address   <= (write_base & "000") or resize(f_reverse(write_index), c_address_bits);
      write_data      <= std_logic_vector(i_sample.q) & std_logic_vector(i_sample.i);
      if inverse = '1' then
        write_data    <= std_logic_vector(i_sample.i) & std_logic_vector(i_sample.q);
      end if;
      write_done      <= i_sample.valid and write_at_last;
      if i_sample.valid = '1' then
        write_index   <= write_index + write_step;
        write_at_last <= '1' when write_index = write_before_last else '0';
        if write_at_last = '1' then
          write_base_last <= '1' when write_base = base_before_last else '0';
          write_base      <= write_base + size(g_max_log2 downto 3);
          if write_base_last = '1' then
            write_base    <= (others => '0');
          end if;
        end if;
      end if;
      if clear = '1' then
        write_enable    <= '0';
        write_done      <= '0';
        write_index     <= (others => '0');
        write_at_last   <= '0';
        write_base      <= (others => '0');
        write_base_last <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Reading
  ------------------------------------------------------------------------------
  read      <= i_room and available;
  read_done <= read and reads_left(reads_left'high);

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if write_done = '1' and read_done = '0' then
        waiting   <= waiting + 1;
        available <= '1';
      elsif write_done = '0' and read_done = '1' then
        waiting   <= waiting - 1;
        available <= or waiting(waiting'high downto 1);
      end if;

      read_address     <= (read_base & "000") or resize(read_index xor half, c_address_bits);
      read_valid       <= read & read_valid(0 to c_read_latency-1);
      read_last        <= read_done & read_last(0 to c_read_latency-1);
      if i_num_frames_known = '0' or frames_read /= i_num_frames then  -- the frame of read_last(0) is counted by now
        read_last(1)   <= '0';
      end if;
      o_frame_read     <= read_done;
      if read = '1' then
        read_index     <= read_index + 1;
        reads_left     <= reads_left - 1;
      end if;
      if read_done = '1' then
        read_index     <= first;
        reads_left     <= count_less_2;
        frames_read    <= frames_read + 1;
        -- With only one result of each frame this can happen in every clock
        read_base_last <= '1' when read_base = base_before_last else '0';
        read_base      <= read_base + size(g_max_log2 downto 3);
        if read_base_last = '1' then
          read_base    <= (others => '0');
        end if;
      end if;
      if clear = '1' then
        waiting        <= (others => '0');
        available      <= '0';
        read_valid     <= (others => '0');
        o_frame_read   <= '0';
        read_index     <= first;
        reads_left     <= count_less_2;
        frames_read    <= (others => '0');
        read_base      <= (others => '0');
        read_base_last <= '0';
      end if;
    end if;
  end process;

  process (i_clk)
    variable ram : t_ram;  -- not a signal: large ones make a simulation slow
    attribute ram_style of ram : variable is "ultra";
  begin
    if rising_edge(i_clk) then
      read_data(1) <= ram(to_integer(read_address));
      for k in read_data'low + 1 to read_data'high loop
        read_data(k) <= read_data(k-1);
      end loop;
      read_word    <= read_data(read_data'high);
      if write_enable = '1' then
        ram(to_integer(write_address)) := write_data;
      end if;
    end if;
  end process;

  o_sample.valid <= read_valid(c_read_latency);
  o_sample.i     <= signed(read_word(c_data_width-1 downto 0));
  o_sample.q     <= signed(read_word(2*c_data_width-1 downto c_data_width));
  o_last         <= read_last(c_read_latency);

end architecture;
