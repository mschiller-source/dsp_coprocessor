--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_tracker_1_0
-- Description: Follows up to 4 navigation satellites at once in one stream of samples. For each of them it takes
--              the carrier off the samples, multiplies them with 8 replicas of its code, and adds them up.
--              Only the sums go on, as records. The loops are in software.
--
-- The settings, 10 words and 8 more for each satellite, and the records are in pkt_tracker_1_0.md.
--
-- The codes are in a memory that software loads. All satellites read it, each code in a fixed turn. A
-- satellite needs a new word every 64 chips, so in 64 clocks or more, and has it after some 20.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;
use dsp_coproc.pkg_axil_1_0.all;
use dsp_coproc.pkg_pkt_shell_1_0.all;
use dsp_coproc.pkg_nco_1_0.all;
use dsp_coproc.pkg_tracker_1_0.all;

entity pkt_tracker_1_0 is
  generic (
    g_block_id        : natural range 0 to 255;
    g_channels        : positive range 1 to 4   := 4;   -- satellites in a packet
    g_code_words_log2 : positive range 9 to 16  := 14;  -- words of 64 chips in the code memory
    g_ram_style       : string                  := "ultra"
  );
  port (
    i_clk             : in  std_logic;
    i_reset           : in  std_logic;  -- synchronous, active high: of the packets
    i_reset_axil      : in  std_logic;  -- the same for the registers. Always together with i_reset
    i_axil            : in  t_axil_to_slave;
    o_axil            : out t_axil_from_slave;
    i_in              : in  t_stream;
    o_in_ready        : out std_logic;
    o_out             : out t_stream;
    i_out_ready       : in  std_logic
  );
end entity;

architecture rtl of pkt_tracker_1_0 is

  constant c_settings_words : positive := c_tracker_common_words + g_channels * c_tracker_channel_words;
  constant c_kind_record    : std_logic_vector(7 downto 0) := x"03";
  constant c_kind_rest      : std_logic_vector(7 downto 0) := x"04";
  subtype t_flags is std_logic_vector(0 to g_channels-1);
  subtype t_channel is natural range 0 to g_channels-1;

  -- Loading the code memory
  signal reset_n            : std_logic;
  signal address            : unsigned(23 downto 0) := (others => '0');
  signal new_address        : std_logic_vector(23 downto 0);
  signal address_write      : std_logic;
  signal data_low           : std_logic_vector(31 downto 0);
  signal data_high          : std_logic_vector(31 downto 0);
  signal data_write         : std_logic;
  signal refused            : unsigned(15 downto 0) := (others => '0');
  signal write_enable       : std_logic := '0';
  signal write_address      : unsigned(g_code_words_log2-1 downto 0);
  signal write_data         : t_word;

  -- Reading it: each code of each satellite has its turn, one after the other
  constant c_turns          : positive := 2 * g_channels;
  constant c_read_latency   : positive := 5;
  type t_ram is array (0 to 2**g_code_words_log2-1) of t_word;
  attribute ram_style       : string;
  type t_pairs is array (0 to g_channels-1) of std_logic_vector(0 to 1);
  type t_addresses is array (0 to g_channels-1) of t_tracker_code_addresses;
  signal turn               : natural range 0 to c_turns-1 := 0;
  signal requests           : t_pairs;
  signal addresses          : t_addresses;
  signal grants             : t_pairs := (others => "00");
  signal read_address       : unsigned(g_code_words_log2-1 downto 0) := (others => '0');
  type t_read_pipe is array (2 to c_read_latency) of t_word;
  signal read_data          : t_read_pipe;
  signal code_word          : t_word;  -- outside of the UltraRAMs, see pkt_coeff_memory_1_0
  attribute dont_touch      : string;
  attribute dont_touch of code_word : signal is "true";
  type t_pairs_pipe is array (1 to c_read_latency) of t_pairs;
  signal grants_delay       : t_pairs_pipe := (others => (others => "00"));

  -- Start of a packet
  signal settings           : t_word_array(0 to c_settings_words-1);
  signal settings_ok        : std_logic;
  signal enabled            : std_logic_vector(7 downto 0);
  signal on_here            : t_flags;
  signal sum_shift          : unsigned(4 downto 0);
  signal boc                : std_logic_vector(0 to c_tracker_shapes-1);
  signal start              : std_logic;
  signal start_late         : std_logic := '0';
  signal fetch              : std_logic := '0';
  signal loading            : std_logic := '0';
  signal load_count         : unsigned(5 downto 0) := (others => '0');
  signal load_delay         : std_logic_vector(1 to 3) := (others => '0');
  type t_load_addresses is array (1 to 3) of unsigned(5 downto 0);
  signal load_address       : t_load_addresses;
  signal shape              : std_logic_vector(47 downto 0);
  signal weight             : signed(10 downto 0);
  signal signed_weight      : t_tracker_weight;
  signal channels_ready     : t_flags;
  signal waits_for_codes    : std_logic := '0';
  signal running            : std_logic := '0';
  signal crowded            : std_logic := '0';  -- records wait
  signal ready              : std_logic := '0';

  -- Samples
  signal valid              : std_logic;
  signal last               : std_logic;
  signal sample_i           : signed(c_tracker_sample_width-1 downto 0);
  signal sample_q           : signed(c_tracker_sample_width-1 downto 0);
  type t_samples is array (1 to c_sincos_latency-1) of t_tracker_sample;
  signal delay_i            : t_samples;
  signal delay_q            : t_samples;
  -- From a sample to its place in the count at the end of a record. The code is 7 clocks behind the carrier.
  constant c_number_delay   : positive := c_sincos_latency + 4 - c_tracker_mixer_stage + c_tracker_sum_stage - 1;
  signal valid_delay        : std_logic_vector(1 to c_number_delay) := (others => '0');
  signal number             : unsigned(31 downto 0);

  -- Records
  type t_counts is array (0 to g_channels-1) of unsigned(2 downto 0);
  type t_numbers is array (0 to g_channels-1) of unsigned(31 downto 0);
  type t_sums is array (0 to g_channels-1) of t_tracker_sum;
  signal records            : t_counts;
  signal record_valid       : t_flags;
  signal record_ready       : t_flags;
  signal record_number      : t_numbers;
  signal record_rest        : t_flags;
  signal sum_valid          : t_flags;
  signal sum_ready          : t_flags;
  signal sums_i             : t_sums;
  signal sums_q             : t_sums;

  -- Sending them, one after the other
  type t_state is (s_find, s_collect, s_send);
  signal state              : t_state := s_find;
  signal channel            : t_channel := 0;
  signal unfinished         : t_flags;                 -- satellites whose rest has not been sent
  signal is_last            : std_logic;               -- this is the last record of the packet
  signal this_number        : unsigned(31 downto 0);
  signal this_rest          : std_logic;
  signal collected          : unsigned(3 downto 0);
  signal chosen_i           : t_tracker_sum;
  signal chosen_q           : t_tracker_sum;
  signal chosen_valid       : std_logic_vector(0 to c_shift_round_latency) := (others => '0');
  signal round_shift        : signed(4 downto 0);
  signal rounded_i          : signed(31 downto 0);
  signal rounded_q          : signed(31 downto 0);
  signal rounded_saturated  : std_logic_vector(0 to 1);
  signal rounded_count      : unsigned(3 downto 0);
  signal saturated          : std_logic;
  type t_buffer is array (0 to c_tracker_correlators-1) of t_word;
  signal rounded            : t_buffer;
  attribute ram_style of rounded : signal is "distributed";
  signal sent               : unsigned(3 downto 0);
  signal room               : std_logic;
  signal word               : t_word;
  signal word_valid         : std_logic := '0';
  signal word_last          : std_logic;
  signal word_saturated     : std_logic;

begin

  ------------------------------------------------------------------------------
  -- Software side
  ------------------------------------------------------------------------------
  reset_n <= not i_reset_axil;

  registers : entity dsp_coproc.pkt_tracker_regs_1_0
    port map (
      aclk               => i_clk,
      areset_n           => reset_n,
      awvalid            => i_axil.awvalid,
      awready            => o_axil.awready,
      awaddr             => i_axil.awaddr(4 downto 2),
      awprot             => "000",
      wvalid             => i_axil.wvalid,
      wready             => o_axil.wready,
      wdata              => i_axil.wdata,
      wstrb              => i_axil.wstrb,
      bvalid             => o_axil.bvalid,
      bready             => i_axil.bready,
      bresp              => o_axil.bresp,
      arvalid            => i_axil.arvalid,
      arready            => o_axil.arready,
      araddr             => i_axil.araddr(4 downto 2),
      arprot             => "000",
      rvalid             => o_axil.rvalid,
      rready             => i_axil.rready,
      rdata              => o_axil.rdata,
      rresp              => o_axil.rresp,
      info_channels_i    => std_logic_vector(to_unsigned(g_channels, 8)),
      info_correlators_i => std_logic_vector(to_unsigned(c_tracker_correlators, 8)),
      info_words_log2_i  => std_logic_vector(to_unsigned(g_code_words_log2, 8)),
      address_index_i    => std_logic_vector(address),
      address_index_o    => new_address,
      address_wr_o       => address_write,
      data_low_o         => data_low,
      data_high_o        => data_high,
      data_high_wr_o     => data_write,
      refused_count_i    => std_logic_vector(refused)
    );

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      write_enable  <= '0';
      write_address <= address(g_code_words_log2-1 downto 0);
      write_data    <= data_high & data_low;
      if address_write = '1' then
        address <= unsigned(new_address);
      elsif data_write = '1' then
        address <= address + 1;
        if address(23 downto g_code_words_log2) /= 0 then
          refused <= refused + 1;
        else
          write_enable <= '1';
        end if;
      end if;
      if i_reset_axil = '1' then
        address      <= (others => '0');
        refused      <= (others => '0');
        write_enable <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Code memory
  ------------------------------------------------------------------------------
  process (i_clk)
    -- Not a signal: large ones make a simulation slow. Zeros are what an UltraRAM starts with.
    variable ram : t_ram := (others => (others => '0'));
    attribute ram_style of ram : variable is g_ram_style;
  begin
    if rising_edge(i_clk) then
      read_data(2) <= ram(to_integer(read_address));
      read_data(3 to c_read_latency) <= read_data(2 to c_read_latency-1);
      if write_enable = '1' then
        ram(to_integer(write_address)) := write_data;
      end if;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      turn   <= 0 when turn = c_turns-1 else turn + 1;
      grants <= (others => "00");
      for c in 0 to g_channels-1 loop
        for k in 0 to 1 loop
          if turn = 2*c + k then
            read_address <= addresses(c)(k)(g_code_words_log2-1 downto 0);
            grants(c)(k) <= requests(c)(k);
          end if;
        end loop;
      end loop;
      code_word    <= read_data(c_read_latency);
      grants_delay <= grants & grants_delay(1 to c_read_latency-1);
      if i_reset = '1' then
        grants       <= (others => "00");
        grants_delay <= (others => (others => "00"));
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Stream side
  ------------------------------------------------------------------------------
  shell : entity dsp_coproc.pkt_shell_1_0
    generic map (
      g_block_id       => g_block_id,
      g_settings_words => c_settings_words,
      g_buffered       => true,
      g_core_latency   => 12,  -- results that can still come when there is no more room
      g_first_width    => c_tracker_sample_width,
      g_word_results   => true
    )
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      i_in_1        => i_in,
      o_in_1_ready  => o_in_ready,
      o_in_2_ready  => open,
      o_out_1       => o_out,
      i_out_1_ready => i_out_ready,
      o_out_2       => open,
      o_settings    => settings,
      i_settings_ok => settings_ok,
      o_room        => room,
      o_active      => open,
      o_start       => start,
      o_valid       => valid,
      o_last        => last,
      o_first_i     => sample_i,
      o_first_q     => sample_q,
      o_second_i    => open,
      o_second_q    => open,
      i_ready       => ready,
      i_valid       => word_valid,
      i_last        => word_last,
      i_word        => word,
      i_saturated   => word_saturated
    );

  enabled     <= settings(1)(7 downto 0);
  sum_shift   <= unsigned(settings(1)(12 downto 8));
  settings_ok <= '1' when unsigned(enabled) /= 0 and unsigned(enabled) < 2**g_channels and sum_shift <= 16 else '0';
  gen_boc : for k in boc'range generate
    boc(k) <= settings(2 + k)(48);
  end generate;

  ------------------------------------------------------------------------------
  -- Start of a packet: the weights go to the tables of all correlators, and the first chips come from the memory.
  -- Until both are there no sample is let in.
  ------------------------------------------------------------------------------
  process (i_clk)
    variable place : natural range 0 to 3;
  begin
    if rising_edge(i_clk) then
      for c in on_here'range loop
        on_here(c) <= enabled(c);
      end loop;
      start_late <= start;
      fetch      <= '0';
      if loading = '1' then
        load_count <= load_count + 1;
        if load_count = 31 then
          fetch    <= '1';
        end if;
        if load_count = 63 then
          loading         <= '0';
          waits_for_codes <= '1';
        end if;
      end if;
      if start = '1' then
        loading    <= '1';
        load_count <= (others => '0');
      end if;

      -- Shape, pattern, signs of the subcarriers, sign of the replica
      load_delay   <= loading & load_delay(1 to 2);
      load_address <= load_count & load_address(1 to 2);
      shape        <= settings(2 + to_integer(load_count(5 downto 3)))(47 downto 0);
      place        := to_integer(load_address(1)(2 downto 1));
      weight       <= signed(shape(12*place + 10 downto 12*place));
      signed_weight <= resize(weight, c_tracker_weight_width);
      if load_address(2)(0) = '1' then
        signed_weight <= -resize(weight, c_tracker_weight_width);
      end if;

      if waits_for_codes = '1' and load_delay = "000" and (channels_ready or not on_here) = t_flags'(others => '1') then
        waits_for_codes <= '0';
        running         <= '1';
      end if;
      if valid = '1' and last = '1' then
        running <= '0';
      end if;
      crowded <= '0';
      for c in records'range loop
        if records(c) >= 2 then
          crowded <= '1';
        end if;
      end loop;
      ready <= running and not crowded;

      if i_reset = '1' then
        loading         <= '0';
        load_delay      <= (others => '0');
        waits_for_codes <= '0';
        running         <= '0';
        ready           <= '0';
        fetch           <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Satellites
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      delay_i     <= sample_i & delay_i(1 to c_sincos_latency-2);
      delay_q     <= sample_q & delay_q(1 to c_sincos_latency-2);
      valid_delay <= valid & valid_delay(1 to c_number_delay-1);
      if start_late = '1' then
        number <= (others => '0');
      elsif valid_delay(c_number_delay) = '1' then
        number <= number + 1;
      end if;
      if i_reset = '1' then
        valid_delay <= (others => '0');
      end if;
    end if;
  end process;

  gen_channels : for c in 0 to g_channels-1 generate
    signal channel_fetch  : std_logic := '0';
    signal channel_start  : std_logic := '0';
    signal channel_valid  : std_logic;
  begin

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        channel_start <= start_late;
        channel_fetch <= fetch and on_here(c);
      end if;
    end process;
    channel_valid <= valid and on_here(c);

    tracker_channel : entity dsp_coproc.tracker_channel_1_0
      port map (
        i_clk            => i_clk,
        i_reset          => i_reset,
        i_settings       => settings(c_tracker_common_words + c*c_tracker_channel_words
                                     to c_tracker_common_words + (c + 1)*c_tracker_channel_words - 1),
        i_pattern_length => unsigned(settings(1)(21 downto 16)),
        i_pattern        => settings(1)(24 + c_tracker_pattern - 1 downto 24),
        i_boc            => boc,
        i_start          => channel_start,
        i_fetch          => channel_fetch,
        o_ready          => channels_ready(c),
        i_weight_write   => load_delay(3),
        i_weight_address => load_address(3),
        i_weight         => signed_weight,
        o_request        => requests(c),
        o_address        => addresses(c),
        i_grant          => grants(c),
        i_word_valid     => grants_delay(c_read_latency)(c),
        i_word           => code_word,
        i_valid          => channel_valid,
        i_last           => last,
        i_i              => delay_i(c_sincos_latency-1),
        i_q              => delay_q(c_sincos_latency-1),
        i_number         => number,
        o_records        => records(c),
        o_record_valid   => record_valid(c),
        i_record_ready   => record_ready(c),
        o_record_number  => record_number(c),
        o_record_rest    => record_rest(c),
        o_sum_valid      => sum_valid(c),
        i_sum_ready      => sum_ready(c),
        o_sum_i          => sums_i(c),
        o_sum_q          => sums_q(c)
      );

    record_ready(c) <= '1' when state = s_find and channel = c else '0';
    sum_ready(c)    <= '1' when state = s_collect and channel = c and collected < c_tracker_correlators else '0';

  end generate;

  ------------------------------------------------------------------------------
  -- Sending the records
  --
  -- The first word says if one of the sums is too large, so all of them are rounded before it goes. A record takes
  -- 26 clocks, and one of the same satellite begins every 64 samples at most. If all of them have records as short
  -- as that, or if the output stops, some have to wait: with 2 of one satellite no more samples are let in. Those on
  -- their way, fewer than 40, can end one more record and the packet. So there is never one without room.
  ------------------------------------------------------------------------------
  round_shift <= signed(sum_shift) - 15;

  round_i : entity dsp_coproc.shift_round_1_0
    generic map (g_in_width => c_tracker_sum_width, g_out_width => 32, g_base_shift => 15)
    port map (i_clk => i_clk, i_shift => round_shift, i_data => chosen_i, o_data => rounded_i, o_saturated => rounded_saturated(0));
  round_q : entity dsp_coproc.shift_round_1_0
    generic map (g_in_width => c_tracker_sum_width, g_out_width => 32, g_base_shift => 15)
    port map (i_clk => i_clk, i_shift => round_shift, i_data => chosen_q, o_data => rounded_q, o_saturated => rounded_saturated(1));

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      chosen_i        <= sums_i(channel);
      chosen_q        <= sums_q(channel);
      chosen_valid(0) <= '0';
      chosen_valid(1 to c_shift_round_latency) <= chosen_valid(0 to c_shift_round_latency-1);
      if chosen_valid(c_shift_round_latency) = '1' then
        rounded(to_integer(rounded_count(2 downto 0))) <= std_logic_vector(rounded_q) & std_logic_vector(rounded_i);
        rounded_count <= rounded_count + 1;
        saturated     <= saturated or rounded_saturated(0) or rounded_saturated(1);
      end if;

      word_valid     <= '0';
      word_last      <= '0';
      word_saturated <= '0';
      case state is
        when s_find =>
          collected     <= (others => '0');
          rounded_count <= (others => '0');
          sent          <= (others => '0');
          saturated     <= '0';
          this_number   <= record_number(channel);
          this_rest     <= record_rest(channel);
          if record_valid(channel) = '1' then
            state   <= s_collect;
          else
            channel <= 0 when channel = g_channels-1 else channel + 1;
          end if;

        when s_collect =>
          is_last <= this_rest;
          for c in unfinished'range loop
            if c /= channel and unfinished(c) = '1' then
              is_last <= '0';
            end if;
          end loop;
          if sum_valid(channel) = '1' and collected < c_tracker_correlators then
            collected       <= collected + 1;
            chosen_valid(0) <= '1';
          end if;
          if rounded_count = c_tracker_correlators then
            state <= s_send;
          end if;

        when s_send =>
          word <= rounded(to_integer(sent(2 downto 0) - 1));
          if sent = 0 then
            word <= c_kind_record & x"00" & "0000000" & saturated & std_logic_vector(to_unsigned(channel, 8)) & std_logic_vector(this_number);
            if this_rest = '1' then
              word(63 downto 56) <= c_kind_rest;
            end if;
          end if;
          if room = '1' then
            sent           <= sent + 1;
            word_valid     <= '1';
            word_saturated <= saturated;
            if sent = c_tracker_correlators then
              word_last <= is_last;
              state     <= s_find;
              channel   <= 0 when channel = g_channels-1 else channel + 1;
              if this_rest = '1' then
                unfinished(channel) <= '0';
              end if;
            end if;
          end if;
      end case;

      if start_late = '1' then
        unfinished <= on_here;
      end if;
      if i_reset = '1' then
        state        <= s_find;
        chosen_valid <= (others => '0');
        word_valid   <= '0';
      end if;
    end if;
  end process;

end architecture;
