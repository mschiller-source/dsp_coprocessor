--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_unpack_1_0
-- Description: Makes a stream of header words and samples from 128-bit beats of memory. Header words
--              and 32+32 bit samples are 64 bits in memory, 16+16 bit samples are 32 bits. The header
--              says which it is, and how long the header is. 16-bit values go to the top of the 32
--              bits, so a full scale sample is full scale in both formats.
--              One word per clock.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;
use dsp_coproc.pkg_axi_sgdma_1_0.all;

entity axi_sgdma_unpack_1_0 is
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;  -- synchronous, active high

    i_beat        : in  t_beat;
    i_last_unit   : in  unsigned(1 downto 0);  -- the last 32 bits of the beat that are used
    i_last        : in  std_logic;             -- the packet ends with this beat
    i_valid       : in  std_logic;
    o_ready       : out std_logic;

    -- While high, a packet that has started is ended with the error bit. No beats may come.
    i_abort       : in  std_logic;
    o_idle        : out std_logic;             -- between packets, and nothing waits at the output

    o_stream      : out t_stream;
    i_stream_ready : in  std_logic
  );
end entity;

architecture rtl of axi_sgdma_unpack_1_0 is

  signal unit         : unsigned(1 downto 0)  := "00";  -- which 32 bits of the beat are next
  signal in_packet    : std_logic := '0';
  signal in_header    : std_logic := '1';               -- the next word is a header word
  signal header_left  : unsigned(15 downto 0);          -- header words after this one
  signal sc32         : std_logic := '0';
  signal valid        : std_logic := '0';

  signal advance      : std_logic;
  signal wide         : std_logic;                      -- the next word is 64 bits in memory
  signal low          : std_logic_vector(31 downto 0);
  signal high         : std_logic_vector(31 downto 0);
  signal beat_done    : std_logic;
  signal half         : std_logic;                      -- the packet ends in the middle of a word

begin

  advance        <= not valid or i_stream_ready;
  o_stream.valid <= valid;
  o_idle         <= not in_packet and not valid;

  wide           <= in_header or sc32;
  low            <= i_beat(32*to_integer(unit) + 31 downto 32*to_integer(unit));
  high           <= i_beat(127 downto 96) when unit(1) = '1' else i_beat(63 downto 32);
  beat_done      <= '1' when unit = i_last_unit or (wide = '1' and unit + 1 = i_last_unit) else '0';
  half           <= '1' when wide = '1' and unit = i_last_unit else '0';
  o_ready        <= advance and beat_done;

  process (i_clk)
    variable start : t_header_start;
  begin
    if rising_edge(i_clk) then
      if advance = '1' then
        valid <= i_valid;

        o_stream.data <= high & low when wide = '1'
                         else low(31 downto 16) & x"0000" & low(15 downto 0) & x"0000";
        o_stream.user                 <= (others => '0');
        o_stream.user(c_tuser_header) <= in_header;
        o_stream.user(c_tuser_error)  <= half;
        o_stream.last                 <= i_last and beat_done;

        if i_valid = '1' then
          unit <= "00" when beat_done = '1' else unit + 2 when wide = '1' else unit + 1;

          in_packet   <= '1';
          header_left <= header_left - 1;
          if in_packet = '0' then
            start       := f_header_start(high & low);
            sc32        <= start.memory_sc32;
            header_left <= start.header_words - 2;
            in_header   <= '1' when start.header_words > 1 else '0';
          elsif header_left = 0 then
            in_header   <= '0';
          end if;
          if i_last = '1' and beat_done = '1' then
            in_packet <= '0';
            in_header <= '1';
          end if;
        elsif i_abort = '1' then
          valid         <= in_packet;
          o_stream.data <= (others => '0');
          o_stream.user(c_tuser_error) <= '1';
          o_stream.last                <= '1';
          unit      <= "00";
          in_packet <= '0';
          in_header <= '1';
        end if;
      end if;

      if i_reset = '1' then
        unit      <= "00";
        in_packet <= '0';
        in_header <= '1';
        valid     <= '0';
      end if;
    end if;
  end process;

end architecture;
