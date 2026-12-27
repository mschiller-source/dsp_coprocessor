--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   tracker_code_1_0
-- Description: Code phase, replicas and sums of one satellite of the tracking block.
--
-- A window of five chips moves along both codes, with the chip of the sample in its middle. Each of the 8
-- correlators picks one of them, and with the subcarriers' signs a weight from a table of its own.
--
-- The correlators work one after the other: correlator k is k clocks behind the first one, and the samples go
-- from one to the next. So when a record ends their sums are complete one after the other too, and go out over
-- one path. Nothing has to hold 8 sums while the next record begins.
--
-- The clocks are counted from i_valid, where a sample is at stage 0. All of it only moves forward, so it does not
-- matter whether the samples come in each clock.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;
use dsp_coproc.pkg_tracker_1_0.all;

entity tracker_code_1_0 is
  port (
    i_clk            : in  std_logic;
    i_reset          : in  std_logic;  -- synchronous, active high

    -- Settings, stable from i_start to the last sum
    i_settings       : in  t_word_array(3 to c_tracker_channel_words-1);
    i_pattern_length : in  unsigned(5 downto 0);
    i_pattern        : in  std_logic_vector(c_tracker_pattern-1 downto 0);
    i_boc            : in  std_logic_vector(0 to c_tracker_shapes-1);  -- shapes with BOC(1,1)
    i_start          : in  std_logic;  -- one clock
    i_fetch          : in  std_logic;  -- one clock, at least 8 clocks later: get the first chips
    o_ready          : out std_logic;  -- the first sample may come. Until i_start

    -- Table of the weights, after i_start and before the first sample. The address is the shape, the
    -- chip is in the pattern, the subcarriers have different signs, the replica is negative
    i_weight_write   : in  std_logic;
    i_weight_address : in  unsigned(5 downto 0);
    i_weight         : in  t_tracker_weight;

    -- Code memory. Both requests stay until their grant, and the address does not change until then.
    o_request        : out std_logic_vector(0 to 1);
    o_address        : out t_tracker_code_addresses;
    i_grant          : in  std_logic_vector(0 to 1);
    i_word_valid     : in  std_logic_vector(0 to 1);
    i_word           : in  t_word;

    i_valid          : in  std_logic;
    i_last           : in  std_logic;  -- of the packet
    -- The same sample, c_tracker_mixer_stage clocks later
    i_i              : in  t_tracker_sample;
    i_q              : in  t_tracker_sample;

    -- A record begins here, c_tracker_sum_stage clocks behind its last sample. That of the rest comes 9 clocks later.
    o_record         : out std_logic;
    o_record_rest    : out std_logic;  -- with o_record: the rest at the end of the packet
    -- Its sums, correlator by correlator
    o_sum_valid      : out std_logic;
    o_sum_i          : out t_tracker_sum;
    o_sum_q          : out t_tracker_sum
  );
end entity;

architecture rtl of tracker_code_1_0 is

  constant c_last         : natural := c_tracker_correlators - 1;

  -- What the settings say, for the clock of i_fetch
  signal length           : unsigned(13 downto 0);
  signal last_chip        : unsigned(13 downto 0);
  signal last_word        : unsigned(7 downto 0);
  signal last_word_chips  : unsigned(6 downto 0);
  signal chip_back        : signed(14 downto 0);      -- two chips before that of the first sample
  signal first_chip       : unsigned(13 downto 0);    -- the same, inside of the code
  signal first_in_last    : std_logic;                -- it is in the last word
  signal first_left       : unsigned(6 downto 0);     -- chips from there to the end of the word
  signal pattern_back     : signed(6 downto 0);       -- place of this chip in the pattern
  signal pattern_back_2   : signed(6 downto 0);
  signal first_pattern    : unsigned(5 downto 0);
  signal pattern_last     : unsigned(5 downto 0);
  signal pattern_before   : unsigned(5 downto 0);     -- the last one but one
  signal pattern_single   : std_logic;
  signal first_record_one : std_logic;                -- the first record ends with the first chip

  -- The words of the code. The next one is there long before the current one ends.
  type t_state is (s_idle, s_first, s_second, s_fill, s_run);
  signal state            : t_state := s_idle;
  signal fill             : unsigned(3 downto 0);
  type t_code_words is array (0 to 1) of t_word;      -- of codes A and B
  signal current          : t_code_words;
  signal coming           : t_code_words;
  signal arrived          : std_logic_vector(0 to 1) := "00";
  signal word_number      : unsigned(7 downto 0);     -- of the coming one
  signal word_is_last     : std_logic;
  signal new_number       : std_logic_vector(1 to 2) := "00";
  signal request          : std_logic_vector(0 to 1) := "00";

  -- The chip that enters the window next
  signal advance          : std_logic := '0';         -- to fill it at the start
  signal move             : std_logic;
  signal index            : unsigned(5 downto 0);     -- in its word
  signal left             : unsigned(6 downto 0);     -- chips in the word from this one on
  signal word_ends        : std_logic;                -- it is the last one of the word
  signal place            : unsigned(5 downto 0);     -- in the pattern
  signal place_ends       : std_logic;
  signal swap             : std_logic := '0';
  signal move_delay       : std_logic_vector(2 to 4) := (others => '0');
  signal index_2          : unsigned(5 downto 0);
  signal index_3          : unsigned(2 downto 0);
  signal place_2          : unsigned(5 downto 0);
  signal place_3          : unsigned(2 downto 0);
  type t_groups is array (0 to 2) of std_logic_vector(7 downto 0);  -- code A, code B, pattern
  signal group_3          : t_groups;
  signal enters           : std_logic_vector(0 to 2);
  type t_window is array (0 to 2) of std_logic_vector(0 to 4);  -- the chip of the sample is number 2
  signal window           : t_window;

  -- Code phase
  signal fraction         : unsigned(33 downto 0);
  signal carry            : std_logic := '0';         -- the next sample is in the next chip
  signal fraction_1       : unsigned(19 downto 0);
  signal record_left      : unsigned(15 downto 0);    -- chips to the end of the record
  signal record_one       : std_logic;                -- this is the last one
  signal valid_delay      : std_logic_vector(1 to 9) := (others => '0');
  signal last_delay       : std_logic_vector(1 to 9);
  signal end_delay        : std_logic_vector(2 to 9);  -- of a record

  -- Which weight
  subtype t_flags is std_logic_vector(0 to c_last);
  type t_positions is array (0 to c_last) of signed(11 downto 0);  -- of the replica: 3 bits for the chip, 9 behind the point
  type t_wholes is array (0 to c_last) of signed(2 downto 0);
  type t_thirds is array (0 to c_last) of unsigned(21 downto 0);
  signal position_2       : t_positions;
  signal low_2            : unsigned(10 downto 0);    -- the lower bits of the fraction are the same for all of them
  signal whole_3          : t_wholes;
  signal three_3          : t_thirds;                 -- three times the fraction
  signal half_3           : t_flags;                  -- second half of the chip
  signal whole_4          : t_wholes;
  signal half_4           : t_flags;
  signal differ_4         : t_flags;                  -- the signs of BOC(6,1) and BOC(1,1)
  signal negative_5       : t_flags;                  -- the chip is a one
  signal special_5        : t_flags;                  -- it is in the pattern
  signal half_5           : t_flags;
  signal differ_5         : t_flags;
  signal boc              : t_flags;                  -- the shape of this correlator has BOC(1,1)

  -- Correlators. The address of the weight is late by the number of the correlator
  subtype t_entry is unsigned(2 downto 0);
  type t_entries is array (natural range <>) of t_entry;
  signal weight_write     : std_logic := '0';         -- when its address is there
  signal weight_in        : t_tracker_weight;
  type t_weights is array (0 to c_last) of t_tracker_weight;
  signal weight_7         : t_weights;
  signal weight_8         : t_weights;
  -- Without this Vivado takes it into the DSP, and the table has to get there in the same clock
  attribute keep          : string;
  attribute keep of weight_7 : signal is "true";
  type t_samples is array (0 to c_last) of t_tracker_sample;
  signal sample_i         : t_samples;
  signal sample_q         : t_samples;
  type t_products is array (0 to c_last) of signed(c_tracker_sample_width+c_tracker_weight_width-1 downto 0);
  signal product_i        : t_products;
  signal product_q        : t_products;
  type t_sums is array (0 to c_last) of t_tracker_sum;
  signal sum_i            : t_sums;
  signal sum_q            : t_sums;
  signal begins           : std_logic;                -- the next sample is the first one of a record
  signal add              : t_flags := (others => '0');
  signal add_first        : t_flags;

  -- Reading the sums
  signal reading          : std_logic := '0';
  signal read_number      : unsigned(2 downto 0);
  signal read_zero        : std_logic := '0';         -- there was no sample in this record
  signal rest_wait        : unsigned(3 downto 0) := (others => '0');
  signal rest_empty       : std_logic;
  signal read_delay       : std_logic_vector(1 to 2) := "00";
  signal zero_delay       : std_logic;
  signal upper            : std_logic;
  type t_halves is array (0 to 1) of t_tracker_sum;
  signal half_i           : t_halves;
  signal half_q           : t_halves;

  -- A phase accumulator, a counter and a table are next to each other in time, but not in the FPGA
  attribute max_fanout    : integer;
  attribute max_fanout of swap : signal is 64;

begin

  ------------------------------------------------------------------------------
  -- Settings. They are there long before i_fetch, so this may take some clocks.
  ------------------------------------------------------------------------------
  length <= unsigned(i_settings(4)(47 downto 34));

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      last_chip       <= length - 1;
      last_word       <= last_chip(13 downto 6);
      last_word_chips <= resize(last_chip(5 downto 0), 7) + 1;

      chip_back       <= signed(resize(unsigned(i_settings(3)(47 downto 34)), 15)) - 2;
      first_chip      <= unsigned(chip_back(13 downto 0));
      if chip_back < 0 then
        first_chip    <= unsigned(chip_back(13 downto 0)) + length;
      end if;
      first_in_last   <= '1' when first_chip(13 downto 6) = last_word else '0';
      first_left      <= to_unsigned(64, 7) - first_chip(5 downto 0);
      if first_in_last = '1' then
        first_left    <= last_word_chips - first_chip(5 downto 0);
      end if;

      -- Twice, for a pattern with one chip
      pattern_back    <= signed(resize(unsigned(i_settings(3)(53 downto 48)), 7)) - 2;
      pattern_back_2  <= pattern_back;
      if pattern_back < 0 then
        pattern_back_2 <= pattern_back + signed(resize(i_pattern_length, 7));
      end if;
      first_pattern   <= unsigned(pattern_back_2(5 downto 0));
      if pattern_back_2 < 0 then
        first_pattern <= unsigned(pattern_back_2(5 downto 0)) + i_pattern_length;
      end if;
      pattern_last    <= i_pattern_length - 1;
      pattern_before  <= i_pattern_length - 2;
      pattern_single  <= '1' when pattern_last = 0 else '0';

      first_record_one <= '1' when unsigned(i_settings(5)(15 downto 0)) = 1 else '0';
      for k in boc'range loop
        boc(k) <= i_boc(to_integer(unsigned(i_settings(6 + k/4)(16*(k mod 4) + 15 downto 16*(k mod 4) + 13))));
      end loop;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Words of the code
  ------------------------------------------------------------------------------
  o_request <= request;
  o_ready   <= '1' when state = s_run else '0';

  process (i_clk)
    variable swap_first : boolean;
  begin
    if rising_edge(i_clk) then
      advance    <= '0';
      swap       <= move and word_ends;
      swap_first := false;

      for k in 0 to 1 loop
        if i_word_valid(k) = '1' then
          coming(k)  <= i_word;
          arrived(k) <= '1';
        end if;
        if i_grant(k) = '1' then
          request(k) <= '0';
        end if;
        o_address(k) <= unsigned(i_settings(5)(16*k + 47 downto 16*k + 32)) + word_number;
      end loop;

      case state is
        when s_idle =>
          null;
        when s_first =>
          if arrived = "11" then
            swap_first := true;
            state      <= s_second;
          end if;
        when s_second =>
          fill <= (others => '0');
          if arrived = "11" then
            state <= s_fill;
          end if;
        when s_fill =>
          -- Five chips, and some clocks until the last one is in the window
          fill <= fill + 1;
          if fill < 5 then
            advance <= '1';
          end if;
          if fill = 11 then
            state <= s_run;
          end if;
        when s_run =>
          null;
      end case;

      if swap = '1' or swap_first then
        current     <= coming;
        arrived     <= "00";
        word_number <= word_number + 1;
        if word_is_last = '1' then
          word_number <= (others => '0');
        end if;
      end if;
      word_is_last <= '1' when word_number = last_word else '0';
      -- The address needs a clock
      new_number(1) <= '1' when swap = '1' or swap_first else '0';
      new_number(2) <= new_number(1);
      if new_number(2) = '1' then
        request <= "11";
      end if;

      if i_start = '1' then
        state <= s_idle;
      end if;
      if i_fetch = '1' then
        state         <= s_first;
        word_number   <= first_chip(13 downto 6);
        arrived       <= "00";
        new_number(1) <= '1';
      end if;
      if i_reset = '1' then
        state      <= s_idle;
        request    <= "00";
        new_number <= "00";
        swap       <= '0';
        advance    <= '0';
      end if;

      assert swap = '0' or arrived = "11" or i_reset = '1' report "a word of the code came too late" severity failure;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- The window. A chip enters it four clocks after move, so the first sample behind carry sees it at stage 4.
  ------------------------------------------------------------------------------
  move <= advance or carry;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if move = '1' then
        index      <= index + 1;
        left       <= left - 1;
        word_ends  <= '1' when left = 2 else '0';
        place      <= place + 1;
        place_ends <= '1' when place = pattern_before else '0';
        if word_ends = '1' then
          index <= (others => '0');
          left  <= last_word_chips when word_is_last = '1' else to_unsigned(64, 7);
        end if;
        if place_ends = '1' then
          place      <= (others => '0');
          place_ends <= pattern_single;
        end if;
      end if;
      if i_fetch = '1' then
        index      <= first_chip(5 downto 0);
        left       <= first_left;
        word_ends  <= '1' when first_left = 1 else '0';
        place      <= first_pattern;
        place_ends <= '1' when first_pattern = pattern_last else '0';
      end if;

      move_delay <= move & move_delay(2 to 3);
      index_2    <= index;
      place_2    <= place;
      -- One of 64 in two clocks
      for n in 0 to 7 loop
        for code in 0 to 1 loop
          group_3(code)(n) <= current(code)(8*n + to_integer(index_2(2 downto 0)));
        end loop;
        group_3(2)(n) <= '0';
        if 8*n + to_integer(place_2(2 downto 0)) < c_tracker_pattern then
          group_3(2)(n) <= i_pattern(8*n + to_integer(place_2(2 downto 0)));
        end if;
      end loop;
      index_3   <= index_2(5 downto 3);
      place_3   <= place_2(5 downto 3);
      enters(0) <= group_3(0)(to_integer(index_3));
      enters(1) <= group_3(1)(to_integer(index_3));
      enters(2) <= group_3(2)(to_integer(place_3));
      if move_delay(4) = '1' then
        for k in window'range loop
          window(k) <= window(k)(1 to 4) & enters(k);
        end loop;
      end if;
      if i_reset = '1' then
        move_delay <= (others => '0');
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Code phase, and where the records end
  ------------------------------------------------------------------------------
  process (i_clk)
    variable next_phase : unsigned(34 downto 0);
  begin
    if rising_edge(i_clk) then
      valid_delay <= i_valid & valid_delay(1 to 8);
      last_delay  <= i_last & last_delay(1 to 8);
      fraction_1  <= fraction(33 downto 14);
      next_phase  := ('0' & fraction) + unsigned(i_settings(4)(33 downto 0));
      carry       <= '0';
      if i_valid = '1' then
        fraction <= next_phase(33 downto 0);
        carry    <= next_phase(34);
      end if;

      -- carry is at stage 1 of the last sample of a chip
      end_delay(3 to 9) <= end_delay(2 to 8);
      end_delay(2)      <= carry and record_one;
      if carry = '1' then
        record_left <= record_left - 1;
        record_one  <= '1' when record_left = 2 else '0';
        if record_one = '1' then
          record_left <= unsigned(i_settings(5)(31 downto 16));
        end if;
      end if;

      if i_fetch = '1' then
        fraction    <= unsigned(i_settings(3)(33 downto 0));
        record_left <= unsigned(i_settings(5)(15 downto 0));
        record_one  <= first_record_one;
      end if;
      if i_reset = '1' then
        valid_delay <= (others => '0');
        carry       <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Replicas
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      low_2        <= fraction_1(10 downto 0);
      weight_write <= i_weight_write;
      weight_in    <= i_weight;
    end if;
  end process;

  gen_replicas : for k in 0 to c_last generate
    signal settings       : std_logic_vector(15 downto 0);
    signal delay          : t_entries(1 to c_last);   -- only the first k are used
    type t_table is array (0 to 63) of std_logic_vector(c_tracker_weight_width-1 downto 0);
    signal table          : t_table;
    attribute ram_style   : string;
    attribute ram_style of table : signal is "distributed";
    signal table_address  : unsigned(5 downto 0);
  begin

    settings <= i_settings(6 + k/4)(16*(k mod 4) + 15 downto 16*(k mod 4));

    process (i_clk)
      variable chosen : natural range 0 to 4;
      variable entry  : t_entries(0 to c_last);
    begin
      if rising_edge(i_clk) then
        position_2(k) <= signed(resize(fraction_1(19 downto 11), 12)) - resize(signed(settings(10 downto 0)), 12);

        whole_3(k)    <= position_2(k)(11 downto 9);
        half_3(k)     <= position_2(k)(8);
        three_3(k)    <= resize(unsigned(position_2(k)(8 downto 0)) & low_2, 22)
                         + shift_left(resize(unsigned(position_2(k)(8 downto 0)) & low_2, 22), 1);

        whole_4(k)    <= whole_3(k);
        half_4(k)     <= half_3(k);
        -- A twelfth of the chip is odd in the lowest bit of 12 * fraction
        differ_4(k)   <= three_3(k)(18) xor half_3(k);

        chosen        := 2;
        if whole_4(k) >= -2 and whole_4(k) <= 2 then  -- always, but a simulation starts with other values
          chosen      := 2 + to_integer(whole_4(k));
        end if;
        negative_5(k) <= window(1)(chosen) when settings(12) = '1' else window(0)(chosen);
        special_5(k)  <= window(2)(chosen);
        half_5(k)     <= half_4(k);
        differ_5(k)   <= differ_4(k);

        entry(0)           := special_5(k) & differ_5(k) & (negative_5(k) xor (half_5(k) and boc(k)));
        entry(1 to c_last) := delay;
        delay              <= entry(0 to c_last-1);
        table_address      <= unsigned(settings(15 downto 13)) & entry(k);
        if i_weight_write = '1' then
          table_address    <= i_weight_address;
        end if;

        if weight_write = '1' then
          table(to_integer(table_address)) <= std_logic_vector(weight_in);
        end if;
        weight_7(k) <= signed(table(to_integer(table_address)));
      end if;
    end process;

  end generate;

  ------------------------------------------------------------------------------
  -- Correlators: two DSP48E2 each, with all of their registers
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if valid_delay(8) = '1' then
        add_first(0) <= begins;
        begins       <= end_delay(8) or last_delay(8);
      end if;
      if i_start = '1' then
        begins       <= '1';
      end if;
      add <= valid_delay(8) & add(0 to c_last-1);
      add_first(1 to c_last) <= add_first(0 to c_last-1);

      sample_i <= i_i & sample_i(0 to c_last-1);
      sample_q <= i_q & sample_q(0 to c_last-1);
      weight_8 <= weight_7;
      for k in 0 to c_last loop
        product_i(k) <= sample_i(k) * weight_8(k);
        product_q(k) <= sample_q(k) * weight_8(k);
        if add(k) = '1' then
          if add_first(k) = '1' then
            sum_i(k) <= resize(product_i(k), c_tracker_sum_width);
            sum_q(k) <= resize(product_q(k), c_tracker_sum_width);
          else
            sum_i(k) <= sum_i(k) + product_i(k);
            sum_q(k) <= sum_q(k) + product_q(k);
          end if;
        end if;
      end loop;
      if i_reset = '1' then
        add <= (others => '0');
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Reading the sums. The rest of the packet stays in the correlators, so it can wait until the record before is read.
  ------------------------------------------------------------------------------
  process (i_clk)
    variable k : natural range 0 to 3;
  begin
    if rising_edge(i_clk) then
      o_record      <= '0';
      o_record_rest <= '0';
      read_number   <= read_number + 1;
      if read_number = c_last then
        reading     <= '0';
      end if;
      if rest_wait /= 0 then
        rest_wait   <= rest_wait - 1;
      end if;

      if valid_delay(9) = '1' and end_delay(9) = '1' then
        reading       <= '1';
        read_zero     <= '0';
        read_number   <= (others => '0');
        o_record      <= '1';
      elsif rest_wait = 1 then
        reading       <= '1';
        read_zero     <= rest_empty;
        read_number   <= (others => '0');
        o_record      <= '1';
        o_record_rest <= '1';
      end if;
      if valid_delay(9) = '1' and last_delay(9) = '1' then
        rest_wait     <= to_unsigned(9, 4);
        rest_empty    <= end_delay(9);
      end if;

      k          := to_integer(read_number(1 downto 0));
      half_i     <= (sum_i(k), sum_i(k + 4));
      half_q     <= (sum_q(k), sum_q(k + 4));
      upper      <= read_number(2);
      zero_delay <= read_zero;
      read_delay <= reading & read_delay(1);
      o_sum_i    <= half_i(1) when upper = '1' else half_i(0);
      o_sum_q    <= half_q(1) when upper = '1' else half_q(0);
      if zero_delay = '1' then
        o_sum_i  <= (others => '0');
        o_sum_q  <= (others => '0');
      end if;

      if i_reset = '1' then
        reading    <= '0';
        read_delay <= "00";
        rest_wait  <= (others => '0');
        o_record   <= '0';
      end if;
    end if;
  end process;
  o_sum_valid <= read_delay(2);

end architecture;
