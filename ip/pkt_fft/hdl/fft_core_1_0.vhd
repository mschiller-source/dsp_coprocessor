--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fft_core_1_0
-- Description: Streaming FFT of 8 to 2**g_max_log2 points, one sample in each clock, forward or inverse.
--
-- Input:   Samples in their normal order. The frames of a packet follow each other directly, or each
--          one starts with the last samples of the one before, for overlap/save. The first frame then
--          starts with zeros. Zeros also fill the last frame of a packet.
-- Stages:  Radix 2**2, decimation in frequency: a multiplication after every second butterfly. A size
--          smaller than the largest one bypasses the first butterflies. Each one divides by 1, 2, 4 or 8.
-- Inverse: The same with I and Q exchanged at both ends. There is no factor of 1/N, but dividing by 2
--          in each stage has the same effect.
-- Output:  In the order of the frequency, see fft_reorder.
--
-- The stages never stop. No result of a frame leaves them before its last sample comes in, so that one
-- waits until there is memory for the frame in fft_reorder.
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

entity fft_core_1_0 is
  generic (
    g_max_log2  : positive range 4 to 13 := 13;
    -- Frames of the largest size in the output memory. 3 are needed for full speed with the largest size.
    -- With 2 the input waits some 150 clocks in every second frame of it.
    g_buffers   : positive range 2 to 8 := 3
  );
  port (
    i_clk       : in  std_logic;
    i_reset     : in  std_logic;  -- synchronous, active high
    i_start     : in  std_logic;  -- at least 4 clocks before the first sample of a packet
    i_settings  : in  t_fft_settings;

    -- 10 more samples can come after o_ready goes low
    i_sample    : in  t_fft_sample;
    i_last      : in  std_logic;  -- of the packet
    o_ready     : out std_logic;

    -- 6 more results can come after i_room goes low
    i_room      : in  std_logic;
    o_sample    : out t_fft_sample;
    o_last      : out std_logic;
    o_saturated : out std_logic   -- somewhere in this packet, until now
  );
end entity;

architecture rtl of fft_core_1_0 is

  constant c_fifo_log2     : positive := 5;
  constant c_history_log2  : positive := g_max_log2 - 1;
  constant c_history_latency : positive := 3;

  subtype t_index is unsigned(g_max_log2-1 downto 0);
  subtype t_history_address is unsigned(c_history_log2-1 downto 0);
  subtype t_sample_bits is std_logic_vector(2*c_data_width-1 downto 0);

  signal size_last         : t_index;
  signal overlap           : unsigned(c_history_log2 downto 0);
  signal max_frames        : unsigned(15 downto 0);

  signal fifo_in           : std_logic_vector(2*c_data_width downto 0);
  signal fifo_out          : std_logic_vector(2*c_data_width downto 0);
  signal fifo_valid        : std_logic;
  signal fifo_ready        : std_logic;
  signal fifo_count        : unsigned(c_fifo_log2 downto 0);
  signal fifo_not_full     : std_logic;

  signal prepare           : std_logic_vector(1 to 2) := (others => '0');
  signal running           : std_logic := '0';
  signal position          : t_index;                               -- in the frame
  signal replaying         : std_logic;                             -- samples of the frame before
  signal ended             : std_logic;                             -- the last sample is in this frame
  signal at_last           : std_logic;
  signal advance           : std_logic;
  signal take              : std_logic;
  signal frames_started    : unsigned(15 downto 0) := (others => '0');  -- those with their last sample in
  signal frames_open       : unsigned(15 downto 0) := (others => '0');  -- of them, those not read
  signal frame_free        : std_logic := '0';
  signal frame_read        : std_logic;
  signal last_frame        : unsigned(15 downto 0);
  signal last_frame_known  : std_logic := '0';

  type t_history is array (0 to 2**c_history_log2-1) of t_sample_bits;
  attribute ram_style      : string;
  function f_history_style return string is
  begin
    if c_history_log2 >= 11 then
      return "ultra";
    end if;
    return "auto";
  end function;
  constant c_history_style : string := f_history_style;
  signal history_write     : t_history_address;
  signal history_read      : t_history_address;
  signal received          : unsigned(c_history_log2 downto 0);     -- samples of this packet, up to all of history
  type t_history_data is array (1 to c_history_latency) of t_sample_bits;
  signal history_data      : t_history_data;

  type t_choice is (c_zero, c_history, c_new);
  type t_choices is array (1 to c_history_latency) of t_choice;
  signal choice            : t_choices;
  type t_new_data is array (1 to c_history_latency) of t_sample_bits;
  signal new_data          : t_new_data;
  signal enter_valid       : std_logic_vector(1 to c_history_latency) := (others => '0');

  signal bypass            : std_logic_vector(g_max_log2 downto 0) := (others => '1');  -- of the stage with this delay_log2
  signal exchange          : std_logic_vector(g_max_log2-1 downto 0);
  signal stage_in          : t_fft_sample_array(0 to g_max_log2);  -- index 0: the first stage
  signal stage_saturated   : std_logic_vector(0 to g_max_log2-1);
  signal twiddle_saturated : std_logic_vector(0 to g_max_log2-1) := (others => '0');
  signal saturated         : std_logic := '0';
  signal ordered           : t_fft_sample;
  signal ordered_last      : std_logic;

begin

  ------------------------------------------------------------------------------
  -- Settings
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      size_last  <= resize(shift_left(to_unsigned(1, g_max_log2 + 1), to_integer(i_settings.size_log2)) - 1, g_max_log2);
      overlap    <= i_settings.overlap(c_history_log2 downto 0);
      max_frames <= shift_left(to_unsigned(g_buffers, 16), to_integer(to_unsigned(g_max_log2, 4) - i_settings.size_log2));
      for k in 0 to g_max_log2 loop
        bypass(k) <= '1' when k >= i_settings.size_log2 else '0';
      end loop;
      for k in 0 to g_max_log2-1 loop
        exchange(k) <= i_settings.input_centered when k + 1 = i_settings.size_log2 else '0';
      end loop;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Frames: samples of the one before, new samples, and zeros after the last one
  ------------------------------------------------------------------------------
  fifo_in <= i_last & std_logic_vector(i_sample.q) & std_logic_vector(i_sample.i);

  fifo : entity dsp_coproc.fifo_sync_1_0
    generic map (g_width => 2*c_data_width + 1, g_depth_log2 => c_fifo_log2, g_ram_style => "distributed")
    port map (
      i_clk   => i_clk,
      i_reset => i_reset,
      i_data  => fifo_in,
      i_valid => i_sample.valid,
      o_ready => fifo_not_full,
      o_data  => fifo_out,
      o_valid => fifo_valid,
      i_ready => fifo_ready,
      o_count => fifo_count
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      o_ready <= '1' when fifo_count < 2**c_fifo_log2 - 12 else '0';
      assert i_sample.valid = '0' or fifo_not_full = '1' or i_reset = '1' report "no room for a sample" severity failure;
    end if;
  end process;

  at_last    <= '1' when position = size_last else '0';
  advance    <= running and (frame_free or not at_last) and (replaying or ended or fifo_valid);
  take       <= advance and not replaying and not ended;
  fifo_ready <= take;

  process (i_clk)
    variable now_ended : std_logic;
  begin
    if rising_edge(i_clk) then
      prepare <= i_start & prepare(1);

      if take = '1' then
        history_write <= history_write + 1;
        history_read  <= history_write + 1 - overlap(c_history_log2-1 downto 0);
        if received(c_history_log2) = '0' then
          received    <= received + 1;
        end if;
      elsif advance = '1' and replaying = '1' then
        history_read  <= history_read + 1;
      end if;

      now_ended := ended or (take and fifo_out(fifo_out'high));
      if advance = '1' then
        ended    <= now_ended;
        position <= position + 1;
        if position + 1 = overlap then
          replaying <= '0';
        end if;
        if at_last = '1' then
          position       <= (others => '0');
          replaying      <= '1' when overlap /= 0 else '0';
          frames_started <= frames_started + 1;
          if now_ended = '1' then
            running          <= '0';
            last_frame       <= frames_started;
            last_frame_known <= '1';
          end if;
        end if;
      end if;

      if advance = '1' and at_last = '1' and frame_read = '0' then
        frames_open <= frames_open + 1;
      elsif frame_read = '1' and not (advance = '1' and at_last = '1') then
        frames_open <= frames_open - 1;
      end if;
      frame_free <= '1' when frames_open < max_frames else '0';

      if prepare(2) = '1' then
        running          <= '1';
        position         <= (others => '0');
        replaying        <= '1' when overlap /= 0 else '0';
        ended            <= '0';
        history_write    <= (others => '0');
        history_read     <= 0 - overlap(c_history_log2-1 downto 0);
        received         <= (others => '0');
        frames_started   <= (others => '0');
        last_frame_known <= '0';
      end if;
      if i_reset = '1' then
        prepare          <= (others => '0');
        running          <= '0';
        frames_open      <= (others => '0');
        last_frame_known <= '0';
      end if;
    end if;
  end process;

  process (i_clk)
    variable history : t_history;  -- not a signal: large ones make a simulation slow
    attribute ram_style of history : variable is c_history_style;
  begin
    if rising_edge(i_clk) then
      history_data(1) <= history(to_integer(history_read));
      for k in 2 to c_history_latency loop
        history_data(k) <= history_data(k-1);
      end loop;
      if take = '1' then
        history(to_integer(history_write)) := fifo_out(t_sample_bits'range);
      end if;
    end if;
  end process;

  process (i_clk)
    variable bits : t_sample_bits;
  begin
    if rising_edge(i_clk) then
      choice(1) <= c_new;
      if replaying = '1' then
        -- Before the start of the packet there are zeros
        choice(1) <= c_zero when resize(position, g_max_log2 + 1) + received < overlap else c_history;
      elsif ended = '1' then
        choice(1) <= c_zero;
      end if;
      new_data(1)                      <= fifo_out(t_sample_bits'range);
      enter_valid                      <= advance & enter_valid(1 to c_history_latency-1);
      choice(2 to c_history_latency)   <= choice(1 to c_history_latency-1);
      new_data(2 to c_history_latency) <= new_data(1 to c_history_latency-1);

      case choice(c_history_latency) is
        when c_zero    => bits := (others => '0');
        when c_history => bits := history_data(c_history_latency);
        when c_new     => bits := new_data(c_history_latency);
      end case;
      stage_in(0).valid <= enter_valid(c_history_latency);
      if i_settings.inverse = '1' then
        stage_in(0).i   <= signed(bits(2*c_data_width-1 downto c_data_width));
        stage_in(0).q   <= signed(bits(c_data_width-1 downto 0));
      else
        stage_in(0).i   <= signed(bits(c_data_width-1 downto 0));
        stage_in(0).q   <= signed(bits(2*c_data_width-1 downto c_data_width));
      end if;
      if i_reset = '1' then
        enter_valid       <= (others => '0');
        stage_in(0).valid <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Stages
  ------------------------------------------------------------------------------
  gen_stages : for k in g_max_log2-1 downto 0 generate
    constant c_stage   : natural := g_max_log2 - 1 - k;
    -- Pairs are counted from the end, so with an odd number of stages the first one is alone
    constant c_second  : boolean := k mod 2 = 0;
    constant c_paired  : boolean := c_second and k + 1 < g_max_log2;
    signal   paired    : std_logic;
    signal   butterfly : t_fft_sample;
  begin
    paired <= not bypass(k + 1);

    stage : entity dsp_coproc.fft_butterfly_1_0
      generic map (g_delay_log2 => k, g_rotate => c_paired)
      port map (
        i_clk       => i_clk,
        i_reset     => i_reset,
        i_start     => i_start,
        i_bypass    => bypass(k),
        i_paired    => paired,
        i_exchange  => exchange(k),
        i_shift     => unsigned(i_settings.shifts(2*k + 1 downto 2*k)),
        i_sample    => stage_in(c_stage),
        o_sample    => butterfly,
        o_saturated => stage_saturated(c_stage)
      );

    gen_twiddle : if c_second and k > 0 generate
      function f_size_log2 return positive is
      begin
        if c_paired then
          return k + 2;
        end if;
        return k + 1;
      end function;
    begin
      twiddle : entity dsp_coproc.fft_twiddle_1_0
        generic map (g_size_log2 => f_size_log2, g_pair => c_paired)
        port map (
          i_clk       => i_clk,
          i_reset     => i_reset,
          i_start     => i_start,
          i_bypass    => bypass(k),
          i_paired    => paired,
          i_sample    => butterfly,
          o_sample    => stage_in(c_stage + 1),
          o_saturated => twiddle_saturated(c_stage)
        );
    else generate
      stage_in(c_stage + 1) <= butterfly;
    end generate;
  end generate;

  ------------------------------------------------------------------------------
  -- Output
  ------------------------------------------------------------------------------
  reorder : entity dsp_coproc.fft_reorder_1_0
    generic map (g_max_log2 => g_max_log2, g_buffers => g_buffers)
    port map (
      i_clk              => i_clk,
      i_reset            => i_reset,
      i_start            => i_start,
      i_settings         => i_settings,
      i_sample           => stage_in(g_max_log2),
      i_last_frame       => last_frame,
      i_last_frame_known => last_frame_known,
      o_frame_read       => frame_read,
      i_room             => i_room,
      o_sample           => ordered,
      o_last             => ordered_last
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      o_sample.valid <= ordered.valid;
      o_sample.i     <= ordered.q when i_settings.inverse = '1' else ordered.i;
      o_sample.q     <= ordered.i when i_settings.inverse = '1' else ordered.q;
      o_last         <= ordered_last;
      if (or stage_saturated) = '1' or (or twiddle_saturated) = '1' then
        saturated <= '1';
      end if;
      if i_reset = '1' or i_start = '1' then
        o_sample.valid <= '0';
        saturated      <= '0';
      end if;
    end if;
  end process;
  o_saturated <= saturated;

end architecture;
