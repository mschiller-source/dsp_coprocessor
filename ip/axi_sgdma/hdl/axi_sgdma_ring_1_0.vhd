--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_sgdma_ring_1_0
-- Description: Reads the descriptors of one channel from the ring in memory, in order, up to the
--              tail that software has set. Reads one ahead, so that the next buffer is known when
--              the channel is done with the one before.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_axi_sgdma_1_0.all;

entity axi_sgdma_ring_1_0 is
  port (
    i_clk          : in  std_logic;
    i_reset        : in  std_logic;  -- synchronous, active high

    i_run          : in  std_logic;  -- when low it stops, and starts from the first descriptor later
    i_ring_base    : in  t_address;
    i_ring_size    : in  unsigned(15 downto 0);
    i_tail         : in  unsigned(15 downto 0);
    o_idle         : out std_logic;  -- no read is on its way
    o_error        : out t_error;    -- not c_error_none for one clock

    o_request      : out t_memory_request;
    i_accept       : in  std_logic;
    i_data         : in  t_read_data;
    i_data_valid   : in  std_logic;

    o_buffer       : out t_buffer;
    o_buffer_valid : out std_logic;
    i_buffer_taken : in  std_logic
  );
end entity;

architecture rtl of axi_sgdma_ring_1_0 is

  type t_state is (s_idle, s_request, s_data);
  signal state   : t_state := s_idle;
  signal index   : unsigned(15 downto 0) := (others => '0');
  signal address : t_address;
  signal request : std_logic := '0';
  signal valid   : std_logic := '0';

begin

  o_idle         <= '1' when state = s_idle else '0';
  o_buffer_valid <= valid;
  -- Only the first 16 bytes: the rest is not for the channel to read
  o_request      <= (valid => request, address => address, beats => to_unsigned(1, 5));

  process (i_clk)
  begin
    if rising_edge(i_clk) then
      o_error <= c_error_none;
      address <= i_ring_base + (index & to_unsigned(0, 5));

      if i_buffer_taken = '1' then
        valid <= '0';
      end if;

      case state is
        when s_idle =>
          if i_run = '0' then
            index <= (others => '0');
            valid <= '0';
          elsif i_tail >= i_ring_size then
            o_error <= c_error_ring;
          elsif index /= i_tail and valid = '0' then
            state <= s_request;
          end if;

        when s_request =>
          -- A clock after s_idle, so address is that of index
          request <= '1';
          if i_accept = '1' then
            request <= '0';
            state   <= s_data;
          end if;

        when s_data =>
          if i_data_valid = '1' then
            if i_data.error = '1' then
              o_error <= c_error_read;
            else
              valid <= '1';
            end if;
            index <= (others => '0') when index = i_ring_size - 1 else index + 1;
            state <= s_idle;
          end if;
          o_buffer <= (descriptor => address,
                       address    => unsigned(i_data.data(c_address_width-1 downto 0)),
                       length     => unsigned(i_data.data(95 downto 64)),
                       last       => i_data.data(96),
                       interrupt  => i_data.data(97));
      end case;

      if i_reset = '1' then
        state   <= s_idle;
        index   <= (others => '0');
        request <= '0';
        valid   <= '0';
      end if;
    end if;
  end process;

end architecture;
