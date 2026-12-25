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
    i_clear      : in  std_logic;  -- synchronous, active high: at a reset, and before a packet

    -- Stable for a whole packet, from some clocks before its first sample
    i_bypass     : in  std_logic;
    i_paired     : in  std_logic;  -- for g_rotate: the stage before this one is not bypassed
    i_exchange   : in  std_logic;  -- the two halves of the input come in the other order
    i_shift      : in  unsigned(1 downto 0);

    i_sample     : in  t_fft_sample;
    o_sample     : out t_fft_sample;
    o_saturated  : out std_logic   -- one clock after the sample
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

  -- Clocks from the address of a read to its data. The difference of two samples must be in the memory
  -- when it is read again D clocks later: 1 needs D >= 2, more need D >= c_latency + 2 because the write
  -- then has a register too. The memory of D = 1 is a single register, that needs no read.
  -- The outputs of a block RAM and of an UltraRAM are slow even with their own registers, so they get another one.
  function f_latency return positive is
  begin
    if g_delay_log2 <= 6 then
      return 1;
    elsif g_delay_log2 <= 10 then
      return 3;
    end if;
    return 4;
  end function;
  constant c_latency      : positive := f_latency;

  subtype t_ram_word is std_logic_vector(2*c_width-1 downto 0);
  type t_ram is array (0 to 2**g_delay_log2-1) of t_ram_word;
  attribute ram_style     : string;

  type t_operation is record
    write   : std_logic;  -- a sample or a difference goes to the memory
    add     : std_logic;  -- second half: the sum goes out, the difference to the memory. If not, the sample is stored.
    drain   : std_logic;  -- a difference goes out, also while a sample is stored
    rotate  : std_logic;  -- with add: the sample is multiplied by -j. I and Q have changed places already.
    address : unsigned(g_delay_log2 downto 0);
    i       : t_fft_part;
    q       : t_fft_part;
  end record;
  type t_operation_array is array (natural range <>) of t_operation;

  -- Copies next to where they are used, because the originals are far away and go to all stages
  signal clear            : std_logic := '1';
  signal bypass           : std_logic := '1';
  signal paired           : std_logic;
  signal exchange         : std_logic;
  signal shift            : unsigned(1 downto 0);
  -- Or synthesis makes one register of the copies in all units
  attribute keep          : string;
  attribute keep of clear, bypass : signal is "true";

  -- Bit g_delay_log2 tells the half, and the one above it the half of the pair
  signal count            : unsigned(g_delay_log2+1 downto 0) := (others => '0');
  signal draining         : std_logic := '0';
  signal drain_address    : unsigned(g_delay_log2 downto 0) := (others => '0');  -- top bit: always 0
  signal address          : unsigned(g_delay_log2 downto 0);
  signal read_address     : unsigned(g_delay_log2 downto 0);
  signal operation        : t_operation_array(0 to c_latency);
  signal valid            : std_logic_vector(0 to c_latency) := (others => '0');  -- the operation has a result
  signal now              : t_operation;
  signal read_data        : t_ram_word;  -- 0 in a stage that is bypassed
  signal write_data       : t_ram_word;

  signal next_i           : signed(c_width-1 downto 0);
  signal next_q           : signed(c_width-1 downto 0);
  signal result_valid     : std_logic_vector(1 to 4) := (others => '0');
  signal result_i         : signed(c_width-1 downto 0);
  signal result_q         : signed(c_width-1 downto 0);
  signal shifted_i        : signed(c_width+2 downto 0);  -- 3 bits behind the point
  signal shifted_q        : signed(c_width+2 downto 0);
  signal rounded_i        : signed(c_width-1 downto 0);
  signal rounded_q        : signed(c_width-1 downto 0);
  signal saturated        : std_logic_vector(1 to 2);

  -- a + b, or with one of them negative, or with one of them 0. All choices fit into the one LUT of each bit in
  -- front of the carry chain, so there is no multiplexer before it or behind it.
  function f_add(
    a, b                   : signed(c_width-1 downto 0);
    use_a, use_b           : std_logic;
    subtract_a, subtract_b : std_logic  -- not both
  ) return signed is
    variable x, y          : signed(c_width-1 downto 0);
    variable carry         : std_logic;
  begin
    x := not a when subtract_a = '1' else a;
    y := not b when subtract_b = '1' else b;
    if use_a = '0' then
      x := (others => '0');
    end if;
    if use_b = '0' then
      y := (others => '0');
    end if;
    carry := (subtract_a and use_a) or (subtract_b and use_b);
    return x + y + ('0' & carry);
  end function;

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
      clear    <= i_clear;
      bypass   <= i_bypass;
      paired   <= i_paired;
      exchange <= i_exchange;
      shift    <= i_shift;
      if i_bypass = '1' then
        shift  <= "00";  -- a bypassed stage changes nothing
      end if;
    end if;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      drain_address <= drain_address + 1;
      if drain_address = 2**g_delay_log2 - 1 then
        draining <= '0';
      end if;
      if i_sample.valid = '1' and bypass = '0' then
        count <= count + 1;
        if (and count(g_delay_log2 downto 0)) = '1' then
          draining      <= '1';
          drain_address <= (others => '0');
        end if;
      end if;
      if clear = '1' then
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
    variable rotate : std_logic;
  begin
    rotate := '0';
    if g_rotate then
      rotate := paired and count(g_delay_log2+1) and count(g_delay_log2);
    end if;
    valid(0)             <= draining or (i_sample.valid and (bypass or count(g_delay_log2)));
    operation(0).write   <= i_sample.valid and not bypass;
    operation(0).add     <= count(g_delay_log2);
    operation(0).drain   <= draining;
    operation(0).rotate  <= rotate;
    operation(0).address <= address;
    operation(0).i       <= i_sample.q when rotate = '1' else i_sample.i;
    operation(0).q       <= i_sample.i when rotate = '1' else i_sample.q;
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      operation(1 to c_latency) <= operation(0 to c_latency-1);
      valid(1 to c_latency)     <= valid(0 to c_latency-1);
      if clear = '1' then
        valid(1 to c_latency)   <= (others => '0');
      end if;
    end if;
  end process;
  now <= operation(c_latency);

  ------------------------------------------------------------------------------
  -- Memory
  ------------------------------------------------------------------------------
  gen_memory : if g_delay_log2 = 0 generate
    process (i_clk)
    begin
      if rising_edge(i_clk) then
        if now.write = '1' then
          read_data <= write_data;
        end if;
        if bypass = '1' then
          read_data <= (others => '0');
        end if;
      end if;
    end process;
  elsif c_latency = 1 generate
    signal ram : t_ram;
    attribute ram_style of ram : signal is c_ram_style;
  begin
    process (i_clk)
    begin
      if rising_edge(i_clk) then
        read_data <= ram(to_integer(read_address));
        if bypass = '1' then
          read_data <= (others => '0');
        end if;
        if now.write = '1' then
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
        if bypass = '1' then
          read_pipe(c_latency) <= (others => '0');
        end if;
        if write_enable_1 = '1' then
          ram(to_integer(write_address_1)) := write_data_1;
        end if;
      end if;
    end process;
    read_data <= read_pipe(c_latency);

    process (i_clk)
    begin
      if rising_edge(i_clk) then
        write_enable_1  <= now.write;
        write_address_1 <= now.address;
        write_data_1    <= write_data;
      end if;
    end process;
  end generate;

  ------------------------------------------------------------------------------
  -- Butterfly
  ------------------------------------------------------------------------------
  process (all)
    variable a_i, a_q     : signed(c_width-1 downto 0);
    variable b_i, b_q     : signed(c_width-1 downto 0);
    variable subtract     : std_logic;
  begin
    a_i    := signed(read_data(c_width-1 downto 0));
    a_q    := signed(read_data(2*c_width-1 downto c_width));
    b_i    := resize(now.i, c_width);
    b_q    := resize(now.q, c_width);

    -- The result: the sum, or a difference from the memory, or in a bypassed stage only the sample
    next_i <= f_add(a_i, b_i, '1', not now.drain, '0', '0');
    next_q <= f_add(a_q, b_q, '1', not now.drain, '0', now.rotate);

    -- For the memory: the difference, or the sample
    subtract := now.add and not exchange;
    write_data(c_width-1 downto 0)         <= std_logic_vector(f_add(a_i, b_i, now.add, '1', exchange, subtract));
    write_data(2*c_width-1 downto c_width) <= std_logic_vector(f_add(a_q, b_q, now.add, '1', exchange,
                                                                     subtract and not now.rotate));
  end process;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      result_i   <= next_i;
      result_q   <= next_q;

      -- Scaling
      shifted_i  <= shift_right(signed'(result_i & "000"), to_integer(shift));
      shifted_q  <= shift_right(signed'(result_q & "000"), to_integer(shift));
      rounded_i  <= f_round(shifted_i);
      rounded_q  <= f_round(shifted_q);
      o_sample.i <= f_saturate(rounded_i);
      o_sample.q <= f_saturate(rounded_q);
      saturated  <= f_too_large(rounded_i) & f_too_large(rounded_q);

      result_valid <= valid(c_latency) & result_valid(1 to 3);
      o_saturated  <= result_valid(4) and (or saturated);
      if clear = '1' then
        result_valid <= (others => '0');
        o_saturated  <= '0';
      end if;
    end if;
  end process;

  o_sample.valid <= result_valid(4);

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      assert draining = '0' or i_sample.valid = '0' or (bypass = '0' and count(g_delay_log2) = '0') or clear = '1'
        report "two results at the same time" severity failure;
    end if;
  end process;

end architecture;
