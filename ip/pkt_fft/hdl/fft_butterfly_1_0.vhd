--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fft_butterfly_1_0
-- Description: One radix 2 stage of the FFT, decimation in frequency, with a feedback memory. Of each
--              2 * D samples it gives first the D sums x(n) + x(n + D), then the D differences.
--              Every sample is then multiplied by 2**-i_shift, rounded to even, and saturated.
--
-- The stage never waits for its output. The sums leave as the second half of the samples arrives,
-- and the differences directly after them, one in each clock, whether or not more samples come. The
-- first half of the next samples cannot overtake them in the memory, and the next sums cannot come
-- before they are gone.
--
-- With g_rotate it is the second stage of a radix 2**2 pair: when the first one of the pair is in use,
-- the last quarter of the samples of the pair is multiplied by -j on the way in.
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

entity fft_butterfly_1_0 is
  generic (
    g_delay_log2 : natural;  -- D is 2**this
    g_rotate     : boolean
  );
  port (
    i_clk        : in  std_logic;
    i_reset      : in  std_logic;  -- synchronous, active high
    i_start      : in  std_logic;  -- before the first sample of a packet

    -- Stable for a whole packet
    i_bypass     : in  std_logic;
    i_paired     : in  std_logic;  -- for g_rotate: the stage before this one is not bypassed
    i_exchange   : in  std_logic;  -- the two halves of the input come in the other order
    i_shift      : in  unsigned(1 downto 0);

    i_sample     : in  t_fft_sample;
    o_sample     : out t_fft_sample;
    o_saturated  : out std_logic
  );
end entity;

architecture rtl of fft_butterfly_1_0 is

  constant c_width        : positive := c_data_width + 1;  -- a sum of two

  function f_ram_style return string is
  begin
    if g_delay_log2 <= 2 then
      return "registers";
    elsif g_delay_log2 <= 6 then
      return "distributed";
    elsif g_delay_log2 <= 10 then
      return "block";
    end if;
    return "ultra";
  end function;
  constant c_ram_style    : string := f_ram_style;

  -- Of a read. The difference of two samples must be in the memory when it is read again D clocks later:
  -- 1 needs D >= 2, more need D >= c_latency + 2 because the write then has a register too.
  function f_latency return natural is
  begin
    if g_delay_log2 = 0 then
      return 0;
    elsif g_delay_log2 <= 6 then
      return 1;
    elsif g_delay_log2 <= 10 then
      return 2;
    end if;
    return 3;
  end function;
  constant c_latency      : natural := f_latency;

  subtype t_ram_word is std_logic_vector(2*c_width-1 downto 0);
  type t_ram is array (0 to 2**g_delay_log2-1) of t_ram_word;
  attribute ram_style     : string;

  type t_operation is record
    store   : std_logic;  -- first half: the sample goes to the memory
    add     : std_logic;  -- second half: the sum goes out, the difference to the memory
    drain   : std_logic;  -- a difference goes out, also while there is a store
    pass    : std_logic;
    rotate  : std_logic;
    address : unsigned(g_delay_log2 downto 0);
    i       : t_fft_part;
    q       : t_fft_part;
  end record;
  type t_operation_array is array (natural range <>) of t_operation;

  -- Bit g_delay_log2 tells the half, and the one above it the half of the pair
  signal count            : unsigned(g_delay_log2+1 downto 0) := (others => '0');
  signal draining         : std_logic := '0';
  signal drain_address    : unsigned(g_delay_log2 downto 0) := (others => '0');  -- top bit: always 0
  signal address          : unsigned(g_delay_log2 downto 0);
  signal read_address     : unsigned(g_delay_log2 downto 0);
  signal operation        : t_operation_array(0 to c_latency);
  signal now              : t_operation;
  signal read_data        : t_ram_word;
  signal write_enable     : std_logic;
  signal write_data       : t_ram_word;

  signal result_valid     : std_logic_vector(1 to 4) := (others => '0');
  signal result_i         : signed(c_width-1 downto 0);
  signal result_q         : signed(c_width-1 downto 0);
  signal shifted_i        : signed(c_width+2 downto 0);  -- 3 bits behind the point
  signal shifted_q        : signed(c_width+2 downto 0);
  signal rounded_i        : signed(c_width-1 downto 0);
  signal rounded_q        : signed(c_width-1 downto 0);
  signal saturated        : std_logic_vector(1 to 2);

  function f_round(value : signed(c_width+2 downto 0)) return signed is
    variable up : std_logic;
  begin
    up := value(2) and (value(3) or value(1) or value(0));
    return value(value'high downto 3) + ('0' & up);
  end function;

  function f_too_large(value : signed(c_width-1 downto 0)) return std_logic is
  begin
    return value(c_width-1) xor value(c_width-2);
  end function;

  function f_saturate(value : signed(c_width-1 downto 0)) return t_fft_part is
    variable result : t_fft_part;
  begin
    result := value(c_data_width-1 downto 0);
    if f_too_large(value) = '1' then
      result                 := (others => not value(c_width-1));
      result(c_data_width-1) := value(c_width-1);
    end if;
    return result;
  end function;

begin

  assert c_latency <= 1 or 2**g_delay_log2 >= c_latency + 2 report "the memory is too slow" severity failure;

  ------------------------------------------------------------------------------
  -- What to do with each sample
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      drain_address <= drain_address + 1;
      if drain_address = 2**g_delay_log2 - 1 then
        draining <= '0';
      end if;
      if i_sample.valid = '1' and i_bypass = '0' then
        count <= count + 1;
        if (and count(g_delay_log2 downto 0)) = '1' then
          draining      <= '1';
          drain_address <= (others => '0');
        end if;
      end if;
      if i_reset = '1' or i_start = '1' then
        count    <= (others => '0');
        draining <= '0';
      end if;
    end if;
  end process;

  process (all)
  begin
    address               <= count(g_delay_log2 downto 0);
    address(g_delay_log2) <= '0';
  end process;
  read_address <= drain_address when draining = '1' else address;

  process (all)
  begin
    operation(0).store   <= i_sample.valid and not i_bypass and not count(g_delay_log2);
    operation(0).add     <= i_sample.valid and not i_bypass and count(g_delay_log2);
    operation(0).pass    <= i_sample.valid and i_bypass;
    operation(0).drain   <= draining;
    operation(0).rotate  <= '0';
    if g_rotate then
      operation(0).rotate <= i_paired and count(g_delay_log2+1);
    end if;
    operation(0).address <= address;
    operation(0).i       <= i_sample.i;
    operation(0).q       <= i_sample.q;
  end process;

  gen_pipeline : for k in 1 to c_latency generate
    process (i_clk)
    begin
      if rising_edge(i_clk) then
        operation(k) <= operation(k-1);
        if i_reset = '1' then
          operation(k).store <= '0';
          operation(k).add   <= '0';
          operation(k).pass  <= '0';
          operation(k).drain <= '0';
        end if;
      end if;
    end process;
  end generate;
  now <= operation(c_latency);

  ------------------------------------------------------------------------------
  -- Memory
  ------------------------------------------------------------------------------
  gen_fast : if c_latency <= 1 generate
    signal ram : t_ram;
    attribute ram_style of ram : signal is c_ram_style;
  begin
    gen_read : if c_latency = 0 generate
      read_data <= ram(to_integer(read_address));
    else generate
      process (i_clk)
      begin
        if rising_edge(i_clk) then
          read_data <= ram(to_integer(read_address));
        end if;
      end process;
    end generate;
    process (i_clk)
    begin
      if rising_edge(i_clk) then
        if write_enable = '1' then
          ram(to_integer(now.address)) <= write_data;
        end if;
      end if;
    end process;
  else generate
    type t_read_pipe is array (1 to c_latency) of t_ram_word;
    signal read_pipe       : t_read_pipe;
    signal write_enable_1  : std_logic := '0';
    signal write_address_1 : unsigned(g_delay_log2 downto 0);
    signal write_data_1    : t_ram_word;
  begin
    process (i_clk)
      variable ram : t_ram;  -- not a signal: large ones make a simulation slow
      attribute ram_style of ram : variable is c_ram_style;
    begin
      if rising_edge(i_clk) then
        read_pipe(1) <= ram(to_integer(read_address));
        for k in 2 to c_latency loop
          read_pipe(k) <= read_pipe(k-1);
        end loop;
        if write_enable_1 = '1' then
          ram(to_integer(write_address_1)) := write_data_1;
        end if;
      end if;
    end process;
    read_data <= read_pipe(c_latency);

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        write_enable_1  <= write_enable;
        write_address_1 <= now.address;
        write_data_1    <= write_data;
      end if;
    end process;
  end generate;

  ------------------------------------------------------------------------------
  -- Butterfly
  ------------------------------------------------------------------------------
  process (all)
    variable a_i, a_q         : signed(c_width-1 downto 0);
    variable b_i, b_q         : signed(c_width-1 downto 0);
    variable store_i, store_q : signed(c_width-1 downto 0);
  begin
    a_i := signed(read_data(c_width-1 downto 0));
    a_q := signed(read_data(2*c_width-1 downto c_width));
    b_i := resize(now.q, c_width) when now.rotate = '1' else resize(now.i, c_width);
    b_q := resize(now.i, c_width) when now.rotate = '1' else resize(now.q, c_width);
    -- The difference, for the memory
    if i_exchange = '1' then
      store_i := b_i - a_i;
      store_q := b_q - a_q;
    else
      store_i := a_i - b_i;
      if now.rotate = '1' then
        store_q := a_q + b_q;
      else
        store_q := a_q - b_q;
      end if;
    end if;
    if now.store = '1' then
      store_i := resize(now.i, c_width);
      store_q := resize(now.q, c_width);
    end if;
    write_data   <= std_logic_vector(store_q) & std_logic_vector(store_i);
    write_enable <= now.store or now.add;
  end process;

  process (i_clk)
    variable a_i, a_q : signed(c_width-1 downto 0);
    variable b_i, b_q : signed(c_width-1 downto 0);
  begin
    if rising_edge(i_clk) then
      a_i := signed(read_data(c_width-1 downto 0));
      a_q := signed(read_data(2*c_width-1 downto c_width));
      b_i := resize(now.q, c_width) when now.rotate = '1' else resize(now.i, c_width);
      b_q := resize(now.i, c_width) when now.rotate = '1' else resize(now.q, c_width);
      if now.drain = '1' then
        result_i <= a_i;
        result_q <= a_q;
      elsif now.pass = '1' then
        result_i <= resize(now.i, c_width);
        result_q <= resize(now.q, c_width);
      else
        result_i <= a_i + b_i;
        if now.rotate = '1' then
          result_q <= a_q - b_q;
        else
          result_q <= a_q + b_q;
        end if;
      end if;

      -- Scaling. A bypassed stage changes nothing.
      if i_bypass = '1' then
        shifted_i <= result_i & "000";
        shifted_q <= result_q & "000";
      else
        shifted_i <= shift_right(signed'(result_i & "000"), to_integer(i_shift));
        shifted_q <= shift_right(signed'(result_q & "000"), to_integer(i_shift));
      end if;
      rounded_i  <= f_round(shifted_i);
      rounded_q  <= f_round(shifted_q);
      o_sample.i <= f_saturate(rounded_i);
      o_sample.q <= f_saturate(rounded_q);
      saturated  <= f_too_large(rounded_i) & f_too_large(rounded_q);

      result_valid <= (now.add or now.drain or now.pass) & result_valid(1 to 3);
      if i_reset = '1' then
        result_valid <= (others => '0');
      end if;
    end if;
  end process;

  o_sample.valid <= result_valid(4);
  o_saturated    <= result_valid(4) and (or saturated);

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      assert not (now.drain = '1' and (now.add = '1' or now.pass = '1')) or i_reset = '1'
        report "two results at the same time" severity failure;
    end if;
  end process;

end architecture;
