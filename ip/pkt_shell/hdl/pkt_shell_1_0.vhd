--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkt_shell_1_0
-- Description: What every processing block needs around its core. Sends the header on, reads the
--              settings of the block from it, applies the gain control, and handles stalls, errors
--              and flags. The core sees only samples, and its settings.
--
-- The core is a pipeline that never stops: it takes a sample whenever o_valid is high and gives a
-- result with i_valid at most g_core_latency clocks later. The shell lets a sample in only when there
-- is room for its result in the FIFO at the output. The core gives one i_last for each o_last. It can
-- give fewer results than it gets samples, but at least the one with i_last. It can also keep a result
-- back until the next one is ready or the packet ends, as fir_core does. That needs no more room.
--
-- With g_buffered the core has memory of its own, and can give more or fewer results than it gets
-- samples. It gets them while i_ready is high, and up to 9 more after that. It gives results while
-- o_room is high, and the last one at most g_core_latency clocks after that.
--
-- Settings word 0 is the gain word, see t_gain:
--   samples to the core   the stream times 2**-in_shift, at full scale for the width of the core.
--                         in_shift_2 is for the second input.
--   stream from the core  the result times out_gain times 2**-out_shift
-- All of them round to even and saturate. Saturation sets the flag at the end of the packet.
-- With g_separate_gains the gain word is only for I, and settings word 1 is the one for Q.
--
-- With g_two_outputs the first output is the input, bit for bit, and the second one has the results.
-- Without, the results are on the first output.
--
-- A packet whose settings are missing or not allowed is not processed: its header goes on, followed
-- by one empty word with TLAST and the error flag. Two inputs of different length are cut to the
-- shorter one, with the error flag.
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

entity pkt_shell_1_0 is
  generic (
    g_block_id        : natural range 0 to 255;
    g_settings_words  : positive := 1;      -- with the gain word
    g_two_inputs      : boolean  := false;
    g_two_outputs     : boolean  := false;
    g_buffered        : boolean  := false;
    g_separate_gains  : boolean  := false;  -- I and Q have a gain word each
    g_core_latency    : positive;           -- at most 40
    g_first_width     : positive := c_data_width;
    g_second_width    : positive := c_coefficient_width;
    g_result_width    : positive := c_data_width;
    -- Bits at the top of the result that are above full scale of the output, for cores whose
    -- result can be larger than their input
    g_result_headroom : natural  := 0;
    -- The results are words that are not samples, from i_word. They go out as they are, without gain.
    g_word_results    : boolean  := false
  );
  port (
    i_clk             : in  std_logic;
    i_reset           : in  std_logic;  -- synchronous, active high

    i_in_1            : in  t_stream;
    o_in_1_ready      : out std_logic;
    i_in_2            : in  t_stream := c_stream_idle;
    o_in_2_ready      : out std_logic;
    o_out_1           : out t_stream;
    i_out_1_ready     : in  std_logic;
    o_out_2           : out t_stream;
    i_out_2_ready     : in  std_logic := '1';

    -- To the core. The settings are stable from o_start to the last result.
    o_settings        : out t_word_array(0 to g_settings_words-1);
    -- The packet needs its settings: from the clock after their last word to the last result, or until the packet is refused
    o_settings_valid  : out std_logic;
    i_settings_ok     : in  std_logic := '1';  -- the core can work with these settings. Read in the first clock of o_settings_valid
    o_active          : out std_logic;         -- from o_start to the last result
    o_start           : out std_logic;         -- one clock, 6 clocks before the first sample of a packet or more
    o_valid           : out std_logic;
    o_last            : out std_logic;
    o_first_i         : out signed(g_first_width-1 downto 0);
    o_first_q         : out signed(g_first_width-1 downto 0);
    o_second_i        : out signed(g_second_width-1 downto 0);
    o_second_q        : out signed(g_second_width-1 downto 0);

    -- What the block writes into its settings as they go by, for software to read: the bits of i_write_mask. The
    -- word is on o_settings_word in the clock of o_settings_taken, and i_write_data has to be there in the same clock.
    -- What it says must not change from that clock on, until o_settings_valid falls.
    o_settings_taken  : out std_logic_vector(0 to g_settings_words-1);
    o_settings_word   : out t_word;
    i_write_data      : in  t_word_array(0 to g_settings_words-1) := (others => (others => '0'));
    i_write_mask      : in  t_word_array(0 to g_settings_words-1) := (others => (others => '0'));

    i_ready           : in  std_logic := '1';  -- only for g_buffered
    o_room            : out std_logic;

    -- From the core
    i_valid           : in  std_logic;
    i_last            : in  std_logic;
    i_result_i        : in  signed(g_result_width-1 downto 0) := (others => '0');
    i_result_q        : in  signed(g_result_width-1 downto 0) := (others => '0');
    i_word            : in  t_word := (others => '0');  -- for g_word_results
    i_saturated       : in  std_logic := '0';  -- with i_valid
    i_error           : in  std_logic := '0'   -- with i_last: the packet gets the error flag
  );
end entity;

architecture rtl of pkt_shell_1_0 is

  type t_state is (s_header, s_settle, s_settle_2, s_check, s_start, s_samples, s_finish, s_error);
  signal state             : t_state := s_header;
  -- A bit for each state: the ready signals depend on it, and still have a long way to go in this clock
  attribute fsm_encoding   : string;
  attribute fsm_encoding of state : signal is "one_hot";

  constant c_fifo_log2     : positive := 6;
  function f_result_delay return positive is
  begin
    if g_word_results then
      return 1;
    end if;
    return c_gain_latency + c_shift_round_latency;
  end function;
  constant c_result_delay  : positive := f_result_delay;
  -- Results that can still come when no more samples are let in, and a few clocks to notice
  constant c_margin        : positive := c_shift_round_latency + g_core_latency + c_result_delay + 8;
  -- An output that is only a copy of the input has nothing on its way. Its FIFO holds the samples
  -- that leave before their results on the other output do.
  function f_margin_1 return positive is
  begin
    if g_two_outputs then
      return 9;
    end if;
    return c_margin;
  end function;
  constant c_stream_width  : positive := c_word_width + c_tuser_width + 1;
  type t_counts is array (1 to 2) of unsigned(c_fifo_log2 downto 0);
  type t_fifo_words is array (1 to 2) of std_logic_vector(c_stream_width-1 downto 0);

  -- Both inputs go to a register first, whatever they are, and all decisions are made behind it. It keeps
  -- its word until that is taken. So no path goes from an input straight to an output or to the FIFO.
  signal in_1              : t_stream := c_stream_idle;
  signal in_2              : t_stream := c_stream_idle;
  signal in_1_take         : std_logic;  -- the word in the register is taken
  signal in_2_take         : std_logic;
  signal in_1_free         : std_logic;  -- the register takes the next one
  signal in_2_free         : std_logic;
  signal in_2_valid        : std_logic;  -- high if there is no second input
  signal in_1_header       : std_logic;
  signal in_2_header       : std_logic;
  signal done_1            : std_logic := '0';  -- the TLAST of this packet has been taken
  signal done_2            : std_logic := '0';
  signal take_sample       : std_logic;
  signal core_ready        : std_logic;
  signal ready_here        : std_logic := '0';  -- i_ready a clock later, so that the FIFO of the core can be far away

  signal settings          : std_logic_vector(g_settings_words*c_word_width-1 downto 0);
  signal settings_valid    : std_logic;
  signal settings_taken    : std_logic_vector(0 to g_settings_words-1);
  -- The word that was taken from the first input in the clock before. The header goes on from here.
  signal passing           : t_stream;
  signal passing_header    : std_logic := '0';
  type t_gains  is array (0 to 1) of t_gain;  -- of I and of Q
  type t_shifts is array (0 to 1) of signed(4 downto 0);
  type t_factors is array (0 to 1) of signed(17 downto 0);
  signal gain              : t_gains;
  signal gain_ok           : std_logic;
  signal core_ok           : std_logic;
  signal settings_ok       : std_logic;  -- both, and the settings are there. Two clocks after them.
  signal in_shift          : t_shifts;
  signal in_shift_2        : t_shifts;
  signal out_shift         : t_shifts;
  signal out_gain          : t_factors;

  signal active            : std_logic := '0';
  signal error             : std_logic := '0';  -- in this packet
  signal saturated         : std_logic := '0';
  signal result_done       : std_logic := '0';  -- the last result is in the FIFO

  -- From the inputs to the core
  signal sample_last       : std_logic;
  signal valid_delay       : std_logic_vector(1 to c_shift_round_latency) := (others => '0');
  signal last_delay        : std_logic_vector(1 to c_shift_round_latency);
  signal in_saturated      : std_logic_vector(1 to 4) := (others => '0');

  -- From the core to the FIFO
  type t_products is array (0 to 1) of signed(g_result_width+17 downto 0);
  type t_results  is array (0 to 1) of signed(g_result_width-1 downto 0);
  type t_words    is array (0 to 1) of signed(31 downto 0);
  signal result            : t_results;
  signal gain_register     : t_factors;
  signal product_register  : t_products;
  signal product           : t_products;
  signal scaled            : t_words;
  signal out_saturated     : std_logic_vector(0 to 1);
  signal word              : t_word;
  signal result_valid      : std_logic_vector(1 to c_result_delay) := (others => '0');
  signal result_last       : std_logic_vector(1 to c_result_delay);

  signal copy_next         : t_stream;                -- a header word, with what the block writes into it
  signal copy              : t_stream;                -- a clock later
  signal copy_samples      : std_logic;               -- to the first output, which only passes them on
  signal error_ends        : std_logic;               -- in s_error: the empty word goes out
  signal computed          : t_stream;                -- results, and the end of a packet with an error
  signal fifo_next         : t_fifo_words;
  signal write_next        : std_logic_vector(1 to 2);
  signal fifo_in           : t_fifo_words;            -- a clock later, so that no decision has to get to all of the RAM
  signal fifo_out          : t_fifo_words;
  signal fifo_write        : std_logic_vector(1 to 2) := "00";
  signal fifo_valid        : std_logic_vector(1 to 2);
  signal fifo_ready        : std_logic_vector(1 to 2);
  signal not_full          : std_logic_vector(1 to 2) := "11";
  signal counts            : t_counts;
  signal room              : std_logic := '0';

  function f_to_slv(stream : t_stream) return std_logic_vector is
  begin
    return stream.last & stream.user & stream.data;
  end function;

begin

  assert not (g_buffered and g_two_outputs) report "g_two_outputs needs results at once" severity failure;
  assert not (g_word_results and g_two_outputs) report "g_word_results is for one output" severity failure;
  assert c_margin < 2**c_fifo_log2 - 4 report "g_core_latency is too large" severity failure;
  assert g_settings_words >= 2 or not g_separate_gains report "Q has no gain word" severity failure;

  ------------------------------------------------------------------------------
  -- Settings
  ------------------------------------------------------------------------------
  read_settings : entity dsp_coproc.pkt_settings_1_0
    generic map (g_block_id => g_block_id, g_settings_words => g_settings_words)
    port map (
      i_clk         => i_clk,
      i_reset       => i_reset,
      s_axis_tdata  => in_1.data,
      s_axis_tuser  => in_1.user,
      s_axis_tlast  => in_1.last,
      s_axis_tvalid => in_1.valid,
      s_axis_tready => in_1_take,
      o_word        => passing.data,
      o_word_user   => passing.user,
      o_word_last   => passing.last,
      o_word_valid  => passing.valid,
      o_settings    => settings,
      o_valid       => settings_valid,
      o_taken       => settings_taken
    );
  -- While the rest of a refused packet is thrown away nothing needs them any more
  o_settings_valid <= '1' when active = '1' or (settings_valid = '1' and state /= s_error and state /= s_finish) else '0';
  o_settings_taken <= settings_taken;
  o_settings_word  <= passing.data;

  gen_settings : for k in 0 to g_settings_words-1 generate
    o_settings(k) <= settings((k + 1)*c_word_width-1 downto k*c_word_width);
  end generate;
  gain(0) <= f_gain(settings(c_word_width-1 downto 0));
  gen_gain_q : if g_separate_gains generate
    gain(1) <= f_gain(settings(2*c_word_width-1 downto c_word_width));
  else generate
    gain(1) <= gain(0);
  end generate;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      gain_ok     <= '1' when f_gain_ok(gain(0)) and f_gain_ok(gain(1)) else '0';
      core_ok     <= i_settings_ok;
      settings_ok <= gain_ok and core_ok and settings_valid;
      for k in 0 to 1 loop
        in_shift(k)   <= gain(k).in_shift(4 downto 0);
        in_shift_2(k) <= gain(k).in_shift_2(4 downto 0);
        out_shift(k)  <= gain(k).out_shift(4 downto 0);
        out_gain(k)   <= gain(k).out_gain;
      end loop;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Inputs
  ------------------------------------------------------------------------------
  in_1_header  <= in_1.user(c_tuser_header);
  in_2_header  <= in_2.user(c_tuser_header);
  in_2_valid   <= in_2.valid when g_two_inputs else '1';
  in_1_free    <= in_1_take or not in_1.valid;
  in_2_free    <= in_2_take or not in_2.valid;
  o_in_1_ready <= in_1_free;
  o_in_2_ready <= in_2_free when g_two_inputs else '0';
  core_ready   <= ready_here when g_buffered else room;
  o_room       <= room;
  take_sample  <= '1' when state = s_samples and core_ready = '1' and in_1.valid = '1' and in_2_valid = '1' else '0';
  sample_last  <= in_1.last or in_2.last when g_two_inputs else in_1.last;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      ready_here <= i_ready;
      if in_1_free = '1' then
        in_1 <= i_in_1;
      end if;
      if in_2_free = '1' and g_two_inputs then
        in_2 <= i_in_2;
      end if;
      if i_reset = '1' then
        in_1.valid <= '0';
        in_2.valid <= '0';
      end if;
    end if;
  end process;

  process (all)
  begin
    case state is
      when s_header =>
        -- The header of the second input is not needed
        in_1_take <= room and in_1.valid and in_1_header;
        in_2_take <= in_2.valid and in_2_header and not done_2;
      when s_samples =>
        in_1_take <= take_sample;
        in_2_take <= take_sample;
      when s_finish =>
        -- Throw away what is left when there was an error
        in_1_take <= not done_1;
        in_2_take <= not done_2;
      when others =>
        in_1_take <= '0';
        in_2_take <= '0';
    end case;
  end process;

  process (i_clk)
    variable last_1 : std_logic;
    variable last_2 : std_logic;
  begin
    if rising_edge(i_clk) then
      o_start <= '0';
      last_1  := in_1.last;
      last_2  := in_2.last when g_two_inputs else in_1.last;
      room    <= '1' when counts(1) < 2**c_fifo_log2 - f_margin_1 and counts(2) < 2**c_fifo_log2 - c_margin else '0';

      if in_1.valid = '1' and in_1_take = '1' and last_1 = '1' then
        done_1 <= '1';
      end if;
      if not g_two_inputs or (in_2.valid = '1' and in_2_take = '1' and last_2 = '1') then
        done_2 <= '1';
      end if;

      case state is
        when s_header =>
          error       <= '0';
          result_done <= '0';
          if in_1.valid = '1' and in_1_header = '1' then
            if in_1_take = '1' and last_1 = '1' then
              -- The packet ends in its header, which has gone on with the error flag
              result_done <= '1';
              state       <= s_finish;
            end if;
          elsif in_1.valid = '1' and g_two_inputs and done_2 = '1' then
            -- The second packet ended in its header
            state <= s_error;
          elsif in_1.valid = '1' and in_2_valid = '1' and (in_2_header = '0' or not g_two_inputs) then
            state <= s_settle;
          end if;

        when s_settle =>
          -- The settings are there now, settings_ok is two clocks later
          state <= s_settle_2;

        when s_settle_2 =>
          state <= s_check;

        when s_check =>
          if settings_ok = '1' then
            o_start <= '1';
            active  <= '1';
            state   <= s_start;
          else
            state   <= s_error;
          end if;

        when s_start =>
          -- The cores get o_start 6 clocks before the first sample
          state <= s_samples;

        when s_samples =>
          if take_sample = '1' and (last_1 = '1' or last_2 = '1') then
            state <= s_finish;
            error <= (last_1 and in_1.user(c_tuser_error)) or (last_1 xor last_2);
            if g_two_inputs and last_2 = '1' and in_2.user(c_tuser_error) = '1' then
              error <= '1';
            end if;
          end if;

        when s_finish =>
          if result_done = '1' and done_1 = '1' and done_2 = '1' then
            done_1 <= '0';
            done_2 <= '0';
            state  <= s_header;
          end if;

        when s_error =>
          if error_ends = '1' then
            result_done <= '1';
            state       <= s_finish;
          end if;
      end case;

      if i_valid = '1' and i_last = '1' and i_error = '1' then
        error <= '1';
      end if;

      if result_valid(c_result_delay) = '1' and result_last(c_result_delay) = '1' then
        result_done <= '1';
        active      <= '0';
      end if;

      if i_reset = '1' then
        state   <= s_header;
        active  <= '0';
        done_1  <= '0';
        done_2  <= '0';
        o_start <= '0';
        room    <= '0';
      end if;
    end if;
  end process;

  o_active   <= active;

  ------------------------------------------------------------------------------
  -- To the core
  ------------------------------------------------------------------------------
  shift_first_i : entity dsp_coproc.shift_round_1_0
    generic map (g_in_width => 32, g_out_width => g_first_width, g_base_shift => 32 - g_first_width)
    port map (i_clk => i_clk, i_shift => in_shift(0), i_data => signed(in_1.data(31 downto 0)),
              o_data => o_first_i, o_saturated => in_saturated(1));
  shift_first_q : entity dsp_coproc.shift_round_1_0
    generic map (g_in_width => 32, g_out_width => g_first_width, g_base_shift => 32 - g_first_width)
    port map (i_clk => i_clk, i_shift => in_shift(1), i_data => signed(in_1.data(63 downto 32)),
              o_data => o_first_q, o_saturated => in_saturated(2));

  gen_second : if g_two_inputs generate
    shift_second_i : entity dsp_coproc.shift_round_1_0
      generic map (g_in_width => 32, g_out_width => g_second_width, g_base_shift => 32 - g_second_width)
      port map (i_clk => i_clk, i_shift => in_shift_2(0), i_data => signed(in_2.data(31 downto 0)),
                o_data => o_second_i, o_saturated => in_saturated(3));
    shift_second_q : entity dsp_coproc.shift_round_1_0
      generic map (g_in_width => 32, g_out_width => g_second_width, g_base_shift => 32 - g_second_width)
      port map (i_clk => i_clk, i_shift => in_shift_2(1), i_data => signed(in_2.data(63 downto 32)),
                o_data => o_second_q, o_saturated => in_saturated(4));
  else generate
    o_second_i <= (others => '0');
    o_second_q <= (others => '0');
  end generate;

  o_valid <= valid_delay(c_shift_round_latency);
  o_last  <= last_delay(c_shift_round_latency);

  ------------------------------------------------------------------------------
  -- From the core
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      valid_delay  <= take_sample & valid_delay(1 to c_shift_round_latency-1);
      last_delay   <= sample_last & last_delay(1 to c_shift_round_latency-1);
      result_valid <= i_valid & result_valid(1 to c_result_delay-1);
      result_last  <= i_last & result_last(1 to c_result_delay-1);

      word         <= i_word;

      -- One DSP48E2 each, with all of its registers
      result           <= (i_result_i, i_result_q);
      gain_register    <= out_gain;
      for k in 0 to 1 loop
        product_register(k) <= result(k) * gain_register(k);
      end loop;
      product          <= product_register;

      -- Gathered here for the end of the packet
      if state = s_header then
        saturated <= '0';
      elsif (o_valid = '1' and (or in_saturated) = '1' and not g_two_outputs)
        or (i_valid = '1' and i_saturated = '1')
        or (result_valid(c_result_delay) = '1' and (or out_saturated) = '1')
        or (take_sample = '1' and in_1.last = '1' and in_1.user(c_tuser_saturated) = '1')
        or (g_two_inputs and take_sample = '1' and in_2.last = '1' and in_2.user(c_tuser_saturated) = '1') then
        saturated <= '1';
      end if;

      if i_reset = '1' then
        valid_delay  <= (others => '0');
        result_valid <= (others => '0');
      end if;
    end if;
  end process;

  gen_scale : for k in 0 to 1 generate
    gen_gain : if not g_word_results generate
      -- out_gain has 16 bits behind the point, and the stream 32 - g_result_width more bits than the result
      scale : entity dsp_coproc.shift_round_1_0
        generic map (g_in_width => g_result_width + 18, g_out_width => 32,
                     g_base_shift => 16 - (32 - g_result_width) - g_result_headroom)
        port map (i_clk => i_clk, i_shift => out_shift(k), i_data => product(k),
                  o_data => scaled(k), o_saturated => out_saturated(k));
    else generate
      scaled(k)        <= signed(word(32*k + 31 downto 32*k));
      out_saturated(k) <= '0';
    end generate;
  end generate;

  ------------------------------------------------------------------------------
  -- Outputs
  ------------------------------------------------------------------------------
  copy_samples <= take_sample when g_two_outputs else '0';
  -- The last word of the header can still be on its way when the second packet has ended in its header
  error_ends   <= room and not copy.valid;

  process (all)
  begin
    copy_next       <= passing;
    copy_next.valid <= passing_header;
    for k in settings_taken'range loop
      if settings_taken(k) = '1' then
        copy_next.data <= (passing.data and not i_write_mask(k)) or (i_write_data(k) and i_write_mask(k));
      end if;
    end loop;
    if passing.last = '1' then
      copy_next.user(c_tuser_error) <= '1';
    end if;

    computed       <= c_stream_idle;
    computed.user(c_tuser_header) <= '1' when g_word_results else '0';
    if state = s_error then
      computed.valid               <= error_ends;
      computed.last                <= '1';
      computed.user(c_tuser_error) <= '1';
    else
      computed.valid <= result_valid(c_result_delay);
      computed.last  <= result_last(c_result_delay);
      computed.data  <= std_logic_vector(scaled(1)) & std_logic_vector(scaled(0));
      if result_last(c_result_delay) = '1' then
        computed.user(c_tuser_error)     <= error;
        computed.user(c_tuser_saturated) <= saturated or (or out_saturated);
      end if;
    end if;
  end process;

  process (all)
    variable both : std_logic;
  begin
    -- The header, and the end after an error, go to both outputs. Nothing else comes at the same time as a header word:
    -- the state has to change some times before the first sample, and s_error waits for the last header word.
    both          := '1' when state = s_error else '0';
    fifo_next(2)  <= f_to_slv(copy) when copy.valid = '1' else f_to_slv(computed);
    write_next(2) <= copy.valid or computed.valid when g_two_outputs else '0';
    if g_two_outputs then
      fifo_next(1)  <= f_to_slv(in_1);
      if copy.valid = '1' then
        fifo_next(1) <= f_to_slv(copy);
      elsif both = '1' then
        fifo_next(1) <= f_to_slv(computed);
      end if;
      write_next(1) <= copy.valid or copy_samples or (computed.valid and both);
    else
      fifo_next(1)  <= f_to_slv(copy) when copy.valid = '1' else f_to_slv(computed);
      write_next(1) <= copy.valid or computed.valid;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      passing_header <= '1' when in_1.valid = '1' and in_1_take = '1' and state = s_header else '0';
      copy           <= copy_next;
      fifo_in        <= fifo_next;
      fifo_write     <= write_next;
      if i_reset = '1' then
        passing_header <= '0';
        copy.valid     <= '0';
        fifo_write     <= "00";
      end if;
    end if;
  end process;

  gen_fifos : for k in 1 to 2 generate
    gen_fifo : if k = 1 or g_two_outputs generate
      fifo : entity dsp_coproc.fifo_sync_1_0
        generic map (g_width => c_stream_width, g_depth_log2 => c_fifo_log2, g_ram_style => "distributed")
        port map (
          i_clk   => i_clk,
          i_reset => i_reset,
          i_data  => fifo_in(k),
          i_valid => fifo_write(k),
          o_ready => not_full(k),
          o_data  => fifo_out(k),
          o_valid => fifo_valid(k),
          i_ready => fifo_ready(k),
          o_count => counts(k)
        );
    else generate
      fifo_out(k)   <= (others => '0');
      fifo_valid(k) <= '0';
      counts(k)     <= (others => '0');
    end generate;
  end generate;

  process (i_clk)
    variable since_sample : natural range 0 to g_core_latency + 1 := g_core_latency + 1;
  begin
    if rising_edge(i_clk) then
      assert (fifo_write and not not_full) = "00" or i_reset = '1' report "no room for a result" severity failure;
      assert copy.valid = '0' or (computed.valid = '0' and copy_samples = '0') or i_reset = '1'
        report "a header word and something else at the same time" severity failure;
      -- The first one only happens if the output stops at a bad time, and this one always
      assert g_buffered or i_valid = '0' or i_reset = '1' or since_sample <= g_core_latency
        report "a result comes later than g_core_latency says" severity failure;
      if o_valid = '1' then
        since_sample := 1;
      elsif since_sample <= g_core_latency then
        since_sample := since_sample + 1;
      end if;
    end if;
  end process;

  fifo_ready    <= i_out_1_ready & i_out_2_ready;
  o_out_1.data  <= fifo_out(1)(c_word_width-1 downto 0);
  o_out_1.user  <= fifo_out(1)(c_word_width+c_tuser_width-1 downto c_word_width);
  o_out_1.last  <= fifo_out(1)(c_stream_width-1);
  o_out_1.valid <= fifo_valid(1);
  o_out_2.data  <= fifo_out(2)(c_word_width-1 downto 0);
  o_out_2.user  <= fifo_out(2)(c_word_width+c_tuser_width-1 downto c_word_width);
  o_out_2.last  <= fifo_out(2)(c_stream_width-1);
  o_out_2.valid <= fifo_valid(2);

end architecture;
