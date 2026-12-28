--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   fir_core_1_0
-- Description: Decimating FIR with symmetric coefficients, for complex samples. With N = g_num_dsps and
--              a decimation D it has 2*N*D taps, h(k) = h(2*N*D-1-k), and gives
--                y(m) = 2**-(17+s) * sum over k = 0 to N*D-1 of
--                       h(k) * (x(m*D+D-1-k) + x(m*D+D-2*N*D+k))
--              rounded to even and saturated. The first 2*N results of a packet are not sent, as
--              samples from before the packet would be in them.
--
-- A tap is one DSP for I and one for Q. In the clock of a sample tap j takes one of its D coefficients,
-- h(j*D + phase). The phase counts down from D-1 to 0 in each block of D samples.
--
-- The taps are in rows of 2, and each column of taps is one DSP cascade. (With more than 32 taps the
-- rows are longer: a column has at most 16.) Row r works r clocks after row 0, as the cascade needs it.
-- The samples do not have to be delayed for that: a memory of a delay line is written in the clock of
-- the tap before it, and read in the clock of the tap after it.
--
--   forward line   a sample goes from tap to tap, 0 to N-1, and is delayed by a block each time
--   at its end     a memory that turns the order of the samples in each block around
--   backward line  from tap N-1 to 0, delayed by a block each time. In this direction the next row works
--                  a clock earlier, and with D = 1 there is no time for that in one block. So a row gets
--                  its samples from two taps before, delayed by two blocks.
--
-- The memories are not cleared. Old samples in them are gone after 2*N-1 blocks. Between them and the DSPs is
-- a register for each sample, as the wires to the DSPs are long. The next memory of a line has no time to wait for it.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_pkt_shell_1_0.all;

entity fir_core_1_0 is
  generic (
    g_num_dsps    : positive range 1 to 256 := 32; -- for I, and the same number for Q
    g_data_width  : positive := 26;                -- of the samples
    -- What set 0 has from the beginning, for filters that software does not change: h(0) to h(N*D-1). It needs i_decimation = D-1
    g_coefficients : integer_vector := (0 => 0)
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;             -- synchronous, active high

    -- Coefficient h(tap*D + phase) of one of 8 sets, but not of the one in use
    i_write       : in  std_logic;
    i_write_set   : in  unsigned(2 downto 0);
    i_write_tap   : in  unsigned(7 downto 0);
    i_write_phase : in  unsigned(3 downto 0);
    i_write_data  : in  signed(17 downto 0);

    -- Stable from i_start to the last result
    i_set         : in  unsigned(2 downto 0);
    i_decimation  : in  unsigned(3 downto 0);  -- D-1
    i_shift       : in  unsigned(3 downto 0);  -- s

    i_start       : in  std_logic;             -- before the first sample of a packet, after o_last
    i_valid       : in  std_logic;
    i_last        : in  std_logic;             -- with i_valid
    i_i           : in  signed(g_data_width-1 downto 0);
    i_q           : in  signed(g_data_width-1 downto 0);

    o_valid       : out std_logic;
    o_last        : out std_logic;             -- one for each i_last
    o_error       : out std_logic;             -- with o_last: the packet was too short for a result
    o_i           : out signed(26 downto 0);
    o_q           : out signed(26 downto 0);
    o_saturated   : out std_logic              -- with o_valid
  );
end entity;

architecture rtl of fir_core_1_0 is

  function f_log2(value : positive) return natural is
  begin
    for k in 0 to 30 loop
      if 2**k >= value then
        return k;
      end if;
    end loop;
    return 31;
  end function;

  -- Taps are counted from the last one here, so that only row 0 can have empty places. A column has at
  -- most 16 taps, see fir_tap_1_0.
  constant c_columns      : positive := 2*((g_num_dsps + 31)/32);
  constant c_rows         : positive := (g_num_dsps + c_columns - 1)/c_columns;

  function f_row(tap : natural) return natural is
  begin
    return c_rows - 1 - (g_num_dsps - 1 - tap)/c_columns;
  end function;

  function f_column(tap : natural) return natural is
  begin
    return (g_num_dsps - 1 - tap) mod c_columns;
  end function;

  -- What the pipeline does in a clock. Element k of the array is k clocks after the sample. Row r works a clock
  -- after element r: each of its memories has a register of its own for the address.
  type t_control is record
    valid   : std_logic;
    phase   : unsigned(3 downto 0);
    reverse : unsigned(3 downto 0);  -- counts down in one block and up in the next one
    odd     : std_logic;             -- every second block
    first   : std_logic;             -- sample of a block
    result  : std_logic;             -- last sample of a block, and its result is sent
    last    : std_logic;             -- sample of the packet
  end record;
  type t_control_array is array (natural range <>) of t_control;
  constant c_control_idle : t_control := (phase => "0000", reverse => "0000", others => '0');

  constant c_levels       : positive := f_log2(c_columns);                -- of adders, before the accumulator
  constant c_add          : positive := c_rows - 1 + 7 + c_levels;        -- a sum goes to the accumulator
  constant c_done         : positive := c_add + 2 + c_shift_round_latency;  -- a result has been rounded
  signal control          : t_control_array(0 to c_done);
  signal control_now      : t_control;
  signal control_delay    : t_control_array(1 to c_done) := (others => c_control_idle);

  signal phase            : unsigned(3 downto 0) := (others => '0');
  signal odd              : std_logic := '0';
  signal blocks_to_drop   : natural range 0 to 2*g_num_dsps := 0;

  -- I is in the lower half
  subtype t_sample is std_logic_vector(2*g_data_width-1 downto 0);
  type t_samples is array (0 to g_num_dsps-1) of t_sample;
  signal forward          : t_samples;
  signal backward         : t_samples;
  signal forward_dsp      : t_samples;  -- a clock later
  signal backward_dsp     : t_samples;

  -- The part of g_coefficients for the taps of a row, as fir_coeff_memory_1_0 needs it
  function f_init(row : natural) return integer_vector is
    constant c_phases : positive := maximum(1, g_coefficients'length/g_num_dsps);
    variable result   : integer_vector(0 to c_phases*c_columns-1) := (others => 0);
    variable tap      : integer;
  begin
    if g_coefficients'length >= g_num_dsps then
      for column in 0 to c_columns-1 loop
        tap := g_num_dsps - 1 - (c_rows - 1 - row)*c_columns - column;
        for phase in 0 to c_phases-1 loop
          if tap >= 0 then
            result(phase*c_columns + column) := g_coefficients(g_coefficients'low + tap*c_phases + phase);
          end if;
        end loop;
      end loop;
    end if;
    return result;
  end function;

  type t_coefficients is array (0 to g_num_dsps-1) of signed(17 downto 0);
  signal coefficient      : t_coefficients;
  signal write_address    : unsigned(6 downto 0);
  signal write_data       : signed(17 downto 0);
  -- Without this Vivado takes the output register of the block RAM into the DSPs, and the way from the
  -- block RAM gets slow
  attribute keep          : string;
  attribute keep of coefficient : signal is "true";
  -- The same for the samples from the distributed RAM
  attribute keep of forward_dsp  : signal is "true";
  attribute keep of backward_dsp : signal is "true";

  constant c_sum_width    : positive := 45 + f_log2(16*g_num_dsps);
  type t_nodes is array (0 to c_levels, 0 to 2**c_levels-1) of signed(c_sum_width-1 downto 0);

  -- The lowest bits of a sum are only needed to know whether it is in the middle between two results
  constant c_low_bits     : positive := 16;
  type t_results is array (0 to 1) of signed(26 downto 0);
  signal result           : t_results;
  signal saturated        : std_logic_vector(0 to 1);
  signal waiting          : std_logic := '0';  -- there is a result in o_i and o_q that has not been sent

begin

  ------------------------------------------------------------------------------
  -- Control
  ------------------------------------------------------------------------------
  control_now.valid   <= i_valid;
  control_now.phase   <= phase;
  control_now.reverse <= phase when odd = '0' else i_decimation - phase;
  control_now.odd     <= odd;
  control_now.first   <= '1' when phase = i_decimation else '0';
  control_now.result  <= '1' when phase = 0 and blocks_to_drop = 0 else '0';
  control_now.last    <= i_last;
  control             <= control_now & control_delay;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      if i_start = '1' or (i_valid = '1' and phase = 0) then
        phase <= i_decimation;
      elsif i_valid = '1' then
        phase <= phase - 1;
      end if;
      if i_valid = '1' and phase = 0 then
        odd <= not odd;
        if blocks_to_drop /= 0 then
          blocks_to_drop <= blocks_to_drop - 1;
        end if;
      end if;
      if i_start = '1' then
        odd            <= '0';
        blocks_to_drop <= 2*g_num_dsps;
      end if;

      control_delay <= control(0 to c_done-1);
      if i_reset = '1' then
        for k in 1 to c_done loop
          control_delay(k).valid <= '0';
        end loop;
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Samples
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      forward(0) <= std_logic_vector(i_q) & std_logic_vector(i_i);
    end if;
  end process;

  gen_forward : for tap in 1 to g_num_dsps-1 generate
    constant c_row : natural := f_row(tap);
  begin
    gen_from : if f_row(tap-1) = c_row generate
      line : entity dsp_coproc.fir_line_1_0
        generic map (g_width => t_sample'length, g_one_address => true)
        port map (
          i_clk           => i_clk,
          i_write         => control(c_row).valid,
          i_write_address => '0' & control(c_row).phase,
          i_data          => forward(tap-1),
          i_read_address  => '0' & control(c_row).phase,
          o_data          => forward(tap)
        );
    else generate
      line : entity dsp_coproc.fir_line_1_0
        generic map (g_width => t_sample'length, g_one_address => false)
        port map (
          i_clk           => i_clk,
          i_write         => control(c_row-1).valid,
          i_write_address => control(c_row-1).odd & control(c_row-1).phase,
          i_data          => forward(tap-1),
          i_read_address  => (not control(c_row).odd) & control(c_row).phase,
          o_data          => forward(tap)
        );
    end generate;
  end generate;

  -- Always written in the place of the sample that is read
  reverse : entity dsp_coproc.fir_line_1_0
    generic map (g_width => t_sample'length, g_one_address => true)
    port map (
      i_clk           => i_clk,
      i_write         => control(c_rows-1).valid,
      i_write_address => '0' & control(c_rows-1).reverse,
      i_data          => forward(g_num_dsps-1),
      i_read_address  => '0' & control(c_rows-1).reverse,
      o_data          => backward(g_num_dsps-1)
    );

  gen_backward : for tap in 0 to g_num_dsps-2 generate
    constant c_row : natural := f_row(tap);
  begin
    gen_from : if f_row(tap+1) = c_row generate
      line : entity dsp_coproc.fir_line_1_0
        generic map (g_width => t_sample'length, g_one_address => true)
        port map (
          i_clk           => i_clk,
          i_write         => control(c_row).valid,
          i_write_address => '0' & control(c_row).phase,
          i_data          => backward(tap+1),
          i_read_address  => '0' & control(c_row).phase,
          o_data          => backward(tap)
        );
    else generate
      line : entity dsp_coproc.fir_line_1_0
        generic map (g_width => t_sample'length, g_one_address => false)
        port map (
          i_clk           => i_clk,
          i_write         => control(c_row+1).valid,
          i_write_address => control(c_row+1).odd & control(c_row+1).phase,
          i_data          => backward(tap+2),
          i_read_address  => control(c_row).odd & control(c_row).phase,
          o_data          => backward(tap)
        );
    end generate;
  end generate;

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      forward_dsp  <= forward;
      backward_dsp <= backward;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Coefficients. They come two clocks after the address, together with the sum of the two samples that they are for.
  -- What software writes takes one clock more to the memories, because these are spread over the whole filter.
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      write_address <= i_write_set & i_write_phase;
      write_data    <= i_write_data;
    end if;
  end process;

  gen_coefficients : for row in 0 to c_rows-1 generate
    signal write       : std_logic_vector(0 to c_columns-1) := (others => '0');
    signal data        : std_logic_vector(18*c_columns-1 downto 0);
  begin

    memory : entity dsp_coproc.fir_coeff_memory_1_0
      generic map (g_columns => c_columns, g_init => f_init(row))
      port map (
        i_clk           => i_clk,
        i_write         => write,
        i_write_address => write_address,
        i_write_data    => write_data,
        i_read_address  => i_set & control(row+1).phase,
        o_data          => data
      );

    gen_columns : for column in 0 to c_columns-1 generate
      constant c_tap : integer := g_num_dsps - 1 - (c_rows - 1 - row)*c_columns - column;
    begin
      gen_tap : if c_tap >= 0 generate
        process (i_clk)
        begin
          if rising_edge(i_clk) then
            write(column) <= '1' when i_write = '1' and i_write_tap = c_tap else '0';
          end if;
        end process;
        coefficient(c_tap) <= signed(data(18*column+17 downto 18*column));
      else generate
        write(column)      <= '0';
      end generate;
    end generate;
  end generate;

  ------------------------------------------------------------------------------
  -- Sums, of I and of Q
  ------------------------------------------------------------------------------
  gen_part : for part in 0 to 1 generate
    type t_sums is array (0 to g_num_dsps-1) of signed(47 downto 0);
    signal sum          : t_sums;
    signal node         : t_nodes := (others => (others => (others => '0')));
    -- In two halves, the upper one a clock later: all bits at once take too long for 450 MHz
    constant c_low      : positive := c_sum_width/2;
    constant c_high     : positive := c_sum_width - c_low;
    signal low          : unsigned(c_low downto 0) := (others => '0');     -- on top what it takes from the upper half
    signal low_late     : unsigned(c_low-1 downto 0) := (others => '0');   -- in the clock of the upper half
    signal high         : signed(c_high-1 downto 0) := (others => '0');
    signal node_high    : signed(c_high-1 downto 0) := (others => '0');
    signal accumulator  : signed(c_sum_width-1 downto 0);
    signal to_round     : signed(c_sum_width-c_low_bits downto 0);
  begin

    gen_taps : for tap in 0 to g_num_dsps-1 generate
      signal sum_before : signed(47 downto 0);
    begin
      gen_first : if tap < c_columns generate
        sum_before <= (others => '0');
      else generate
        sum_before <= sum(tap - c_columns);
      end generate;

      dsp : entity dsp_coproc.fir_tap_1_0
        generic map (g_data_width => g_data_width)
        port map (
          i_clk         => i_clk,
          i_forward     => signed(forward_dsp(tap)(g_data_width*(part+1)-1 downto g_data_width*part)),
          i_backward    => signed(backward_dsp(tap)(g_data_width*(part+1)-1 downto g_data_width*part)),
          i_coefficient => coefficient(tap),
          i_sum         => sum_before,
          o_sum         => sum(tap)
        );

      gen_last : if f_row(tap) = c_rows - 1 generate
        -- A register, as the DSPs take a part of the clock, and the adder of the accumulator most of it
        process (i_clk)
        begin
          if rising_edge(i_clk) then
            node(0, f_column(tap)) <= resize(sum(tap), c_sum_width);
          end if;
        end process;
      end generate;
    end generate;

    gen_levels : for level in 1 to c_levels generate
      gen_nodes : for k in 0 to 2**(c_levels-level)-1 generate
        process (i_clk)
        begin
          if rising_edge(i_clk) then
            node(level, k) <= node(level-1, 2*k) + node(level-1, 2*k+1);
          end if;
        end process;
      end generate;
    end generate;

    -- The taps have made negative sums
    process (i_clk)
      variable before_low  : unsigned(c_low-1 downto 0);
      variable before_high : signed(c_high-1 downto 0);
      variable difference  : signed(c_high downto 0);
    begin
      if rising_edge(i_clk) then
        before_low := (others => '0') when control(c_add).first = '1' else low(c_low-1 downto 0);
        if control(c_add).valid = '1' then
          low <= ('0' & before_low) - ('0' & unsigned(node(c_levels, 0)(c_low-1 downto 0)));
        end if;
        low_late  <= low(c_low-1 downto 0);
        node_high <= node(c_levels, 0)(c_sum_width-1 downto c_low);

        -- One bit more at the lower end takes away what the lower half needs, without another adder
        before_high := (others => '0') when control(c_add+1).first = '1' else high;
        difference  := (before_high & '0') - (node_high & low(c_low));
        if control(c_add+1).valid = '1' then
          high <= difference(c_high downto 1);
        end if;
      end if;
    end process;
    accumulator <= high & signed(low_late);

    to_round <= accumulator(c_sum_width-1 downto c_low_bits) & (or accumulator(c_low_bits-1 downto 0));

    -- To the right by 2 + s bits, which are given as 18 and s - 16: so the block needs no extra bits
    round : entity dsp_coproc.shift_round_1_0
      generic map (g_in_width => to_round'length, g_out_width => 27, g_base_shift => 18)
      port map (
        i_clk       => i_clk,
        i_shift     => signed('1' & i_shift),
        i_data      => to_round,
        o_data      => result(part),
        o_saturated => saturated(part)
      );
  end generate;

  ------------------------------------------------------------------------------
  -- Results. Each one waits in the output registers until the next one comes or the packet ends: only
  -- then it is known whether it is the last one.
  ------------------------------------------------------------------------------
  process (i_clk)
    variable have_result : std_logic;
  begin
    if rising_edge(i_clk) then
      have_result := waiting or (control(c_done).valid and control(c_done).result);
      waiting     <= have_result;
      o_valid     <= have_result and control(c_done-1).valid and control(c_done-1).result;
      o_last      <= '0';
      o_error     <= '0';
      if control(c_done).valid = '1' and control(c_done).result = '1' then
        o_i         <= result(0);
        o_q         <= result(1);
        o_saturated <= or saturated;
      end if;
      if control(c_done).valid = '1' and control(c_done).last = '1' then
        o_valid     <= '1';
        o_last      <= '1';
        o_error     <= not have_result;
        waiting     <= '0';
      end if;
      if i_start = '1' then
        o_i         <= (others => '0');
        o_q         <= (others => '0');
        o_saturated <= '0';
      end if;
      if i_reset = '1' then
        o_valid     <= '0';
        waiting     <= '0';
      end if;
    end if;
  end process;

end architecture;
