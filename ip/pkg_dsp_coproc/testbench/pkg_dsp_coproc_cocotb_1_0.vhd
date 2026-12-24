--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_dsp_coproc_cocotb_1_0
-- Description: Gives the header functions of pkg_dsp_coproc_1_0 ports, for the cocotb test that
--              compares them with dsp_coproc_python/packet_1_0.py.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
library dsp_coproc;
use dsp_coproc.pkg_dsp_coproc_1_0.all;

entity pkg_dsp_coproc_cocotb_1_0 is
  port (
    -- Word 0 in the lowest bits
    i_common         : in  std_logic_vector(c_common_words*c_word_width-1 downto 0);
    i_hop            : in  t_word;
    i_gain           : in  t_word;

    o_header_ok      : out std_logic;
    o_num_hops       : out unsigned(7 downto 0);
    o_header_words   : out unsigned(15 downto 0);
    o_format_in      : out unsigned(1 downto 0);
    o_format_out     : out unsigned(1 downto 0);
    o_source_is_beam : out std_logic;
    o_tsi            : out unsigned(1 downto 0);
    o_tsf            : out unsigned(1 downto 0);
    o_entry_hop      : out unsigned(3 downto 0);
    o_entry_second   : out std_logic;

    o_tag            : out std_logic_vector(31 downto 0);
    o_time_integer   : out unsigned(31 downto 0);
    o_time_fraction  : out unsigned(63 downto 0);
    o_frequency      : out signed(63 downto 0);
    o_sample_rate    : out signed(63 downto 0);
    o_num_samples    : out unsigned(63 downto 0);
    o_source_id      : out unsigned(15 downto 0);

    o_settings_ok    : out std_logic;
    o_block_id       : out unsigned(7 downto 0);
    -- used, second input, hop
    o_first_output   : out std_logic_vector(5 downto 0);
    o_second_output  : out std_logic_vector(5 downto 0);
    o_settings_start : out unsigned(15 downto 0);
    o_settings_words : out unsigned(15 downto 0);

    o_in_shift       : out signed(7 downto 0);
    o_in_shift_2     : out signed(7 downto 0);
    o_out_shift      : out signed(7 downto 0);
    o_out_gain       : out signed(17 downto 0)
  );
end entity;

architecture sim of pkg_dsp_coproc_cocotb_1_0 is
begin

  process (all)
    variable words    : t_word_array(0 to c_common_words-1);
    variable start    : t_header_start;
    variable metadata : t_metadata;
    variable hop      : t_hop;
    variable gain     : t_gain;
  begin
    for i in words'range loop
      words(i) := i_common((i+1)*c_word_width-1 downto i*c_word_width);
    end loop;

    start            := f_header_start(words(0));
    o_header_ok      <= '1' when f_header_ok(start) else '0';
    o_num_hops       <= start.num_hops;
    o_header_words   <= start.header_words;
    o_format_in      <= unsigned(start.format_in);
    o_format_out     <= unsigned(start.format_out);
    o_source_is_beam <= start.source_is_beam;
    o_tsi            <= start.tsi;
    o_tsf            <= start.tsf;
    o_entry_hop      <= start.entry_hop;
    o_entry_second   <= start.entry_second;

    metadata         := f_metadata(words);
    o_tag            <= metadata.tag;
    o_time_integer   <= metadata.time_integer;
    o_time_fraction  <= metadata.time_fraction;
    o_frequency      <= metadata.frequency;
    o_sample_rate    <= metadata.sample_rate;
    o_num_samples    <= metadata.num_samples;
    o_source_id      <= metadata.source_id;

    hop              := f_hop(i_hop);
    o_settings_ok    <= '1' when f_settings_ok(start, hop) else '0';
    o_block_id       <= hop.block_id;
    o_first_output   <= hop.first_output.used & hop.first_output.second_input
                        & std_logic_vector(hop.first_output.hop);
    o_second_output  <= hop.second_output.used & hop.second_output.second_input
                        & std_logic_vector(hop.second_output.hop);
    o_settings_start <= hop.settings_start;
    o_settings_words <= hop.settings_words;

    gain             := f_gain(i_gain);
    o_in_shift       <= gain.in_shift;
    o_in_shift_2     <= gain.in_shift_2;
    o_out_shift      <= gain.out_shift;
    o_out_gain       <= gain.out_gain;
  end process;

end architecture;
