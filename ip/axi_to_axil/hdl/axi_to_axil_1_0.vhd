--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   axi_to_axil_1_0
-- Description: Connects a processor with an AXI4 port to registers with AXI4-Lite. It takes bursts of any
--              kind and length, and makes one access of 32 bits after the other of them, lowest address
--              first. So software can use registers with accesses of any size, and also copy blocks.
--              One write and one read at a time, which do not wait for each other.
--
-- A processor can take an error in the answer to a write as a fault of the whole system: Linux stops then.
-- So all answers are OKAY unless g_report_errors is set, and what cannot be read is all ones.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library dsp_coproc;
use dsp_coproc.pkg_axil_1_0.all;

entity axi_to_axil_1_0 is
  generic (
    g_data_width    : positive range 32 to 128 := 128;  -- 32, 64 or 128
    g_id_width      : positive := 16;
    g_report_errors : boolean := false
  );
  port (
    i_clk         : in  std_logic;
    i_reset       : in  std_logic;  -- synchronous, active high

    s_axi_awid    : in  std_logic_vector(g_id_width-1 downto 0);
    s_axi_awaddr  : in  std_logic_vector(c_axil_address_width-1 downto 0);
    s_axi_awlen   : in  std_logic_vector(7 downto 0);
    s_axi_awsize  : in  std_logic_vector(2 downto 0);
    s_axi_awburst : in  std_logic_vector(1 downto 0);
    s_axi_awvalid : in  std_logic;
    s_axi_awready : out std_logic;
    s_axi_wdata   : in  std_logic_vector(g_data_width-1 downto 0);
    s_axi_wstrb   : in  std_logic_vector(g_data_width/8-1 downto 0);
    s_axi_wlast   : in  std_logic;  -- not used, the length says it
    s_axi_wvalid  : in  std_logic;
    s_axi_wready  : out std_logic;
    s_axi_bid     : out std_logic_vector(g_id_width-1 downto 0);
    s_axi_bresp   : out std_logic_vector(1 downto 0);
    s_axi_bvalid  : out std_logic;
    s_axi_bready  : in  std_logic;
    s_axi_arid    : in  std_logic_vector(g_id_width-1 downto 0);
    s_axi_araddr  : in  std_logic_vector(c_axil_address_width-1 downto 0);
    s_axi_arlen   : in  std_logic_vector(7 downto 0);
    s_axi_arsize  : in  std_logic_vector(2 downto 0);
    s_axi_arburst : in  std_logic_vector(1 downto 0);
    s_axi_arvalid : in  std_logic;
    s_axi_arready : out std_logic;
    s_axi_rid     : out std_logic_vector(g_id_width-1 downto 0);
    s_axi_rdata   : out std_logic_vector(g_data_width-1 downto 0) := (others => '0');
    s_axi_rresp   : out std_logic_vector(1 downto 0);
    s_axi_rlast   : out std_logic;
    s_axi_rvalid  : out std_logic;
    s_axi_rready  : in  std_logic;

    o_axil        : out t_axil_to_slave;
    i_axil        : in  t_axil_from_slave
  );
end entity;

architecture rtl of axi_to_axil_1_0 is

  constant c_words      : positive := g_data_width/32;  -- in a beat

  subtype t_address is unsigned(c_axil_address_width-1 downto 0);
  subtype t_offset  is unsigned(11 downto 0);  -- no burst crosses a multiple of 4 KB

  -- Where a burst is, and what is left of it
  type t_burst is record
    start     : t_address;  -- of this beat
    address   : t_address;  -- of this word
    beats     : unsigned(7 downto 0);          -- behind this one
    size      : std_logic_vector(2 downto 0);
    kind      : std_logic_vector(1 downto 0);
    size_mask : t_offset;  -- the bits of the address inside a beat
    wrap_mask : t_offset;  -- those that count from beat to beat
  end record;

  constant c_fixed      : std_logic_vector(1 downto 0) := "00";
  constant c_wrap       : std_logic_vector(1 downto 0) := "10";

  -- The first clock after the address: the masks are the same for the whole burst
  procedure p_masks(signal burst : inout t_burst) is
    variable size_mask : t_offset;
  begin
    size_mask       := resize(shift_left(to_unsigned(1, 8), to_integer(unsigned(burst.size))) - 1, t_offset'length);
    burst.size_mask <= size_mask;
    burst.wrap_mask <= (others => '1');
    if burst.kind = c_wrap then
      burst.wrap_mask <= resize(shift_left(resize(burst.beats, 16), to_integer(unsigned(burst.size))), t_offset'length)
                         or size_mask;
    end if;
  end procedure;

  function f_last_word(burst : t_burst) return boolean is
  begin
    return (burst.address(t_offset'range) or to_unsigned(3, t_offset'length) or not burst.size_mask) = (t_offset'range => '1');
  end function;

  function f_next_beat(burst : t_burst) return t_address is
    variable following : t_offset;
    variable result    : t_address := burst.start;
  begin
    if burst.kind /= c_fixed then
      following := (burst.start(t_offset'range) or burst.size_mask) + 1;
      result(t_offset'range) := (burst.start(t_offset'range) and not burst.wrap_mask) or (following and burst.wrap_mask);
    end if;
    return result;
  end function;

  function f_word(address : t_address) return natural is
  begin
    return to_integer(address(3 downto 2)) mod c_words;
  end function;

  function f_response(failed : std_logic) return std_logic_vector is
  begin
    if g_report_errors and failed = '1' then
      return c_axil_decerr;
    end if;
    return c_axil_okay;
  end function;

  type t_wr_state is (s_address, s_masks, s_data, s_word, s_access, s_next, s_answer);
  signal wr_state       : t_wr_state := s_address;
  signal wr             : t_burst;
  signal wr_failed      : std_logic;
  signal awready        : std_logic := '0';
  signal wready         : std_logic := '0';
  signal bvalid         : std_logic := '0';
  signal wdata          : std_logic_vector(g_data_width-1 downto 0);
  signal wstrb          : std_logic_vector(g_data_width/8-1 downto 0);
  signal axil_awvalid   : std_logic := '0';
  signal axil_wvalid    : std_logic := '0';
  signal axil_wdata     : std_logic_vector(31 downto 0);
  signal axil_wstrb     : std_logic_vector(3 downto 0);

  type t_rd_state is (s_address, s_masks, s_access, s_next, s_answer);
  signal rd_state       : t_rd_state := s_address;
  signal rd             : t_burst;
  signal rd_failed      : std_logic;
  signal arready        : std_logic := '0';
  signal rvalid         : std_logic := '0';
  signal axil_arvalid   : std_logic := '0';

begin

  assert g_data_width = 32 or g_data_width = 64 or g_data_width = 128
    report "g_data_width has to be 32, 64 or 128" severity failure;

  s_axi_awready <= awready;
  s_axi_wready  <= wready;
  s_axi_bvalid  <= bvalid;
  s_axi_arready <= arready;
  s_axi_rvalid  <= rvalid;

  o_axil <= (awaddr  => std_logic_vector(wr.address(t_address'high downto 2)) & "00",
             awvalid => axil_awvalid,
             wdata   => axil_wdata,
             wstrb   => axil_wstrb,
             wvalid  => axil_wvalid,
             bready  => '1',
             araddr  => std_logic_vector(rd.address(t_address'high downto 2)) & "00",
             arvalid => axil_arvalid,
             rready  => '1');

  ------------------------------------------------------------------------------
  -- Writes
  ------------------------------------------------------------------------------
  process (i_clk)
    variable strobe : std_logic_vector(3 downto 0);
  begin
    if rising_edge(i_clk) then
      case wr_state is
        when s_address =>
          awready    <= '1';
          wr_failed  <= '0';
          wr.start   <= unsigned(s_axi_awaddr);
          wr.beats   <= unsigned(s_axi_awlen);
          wr.size    <= s_axi_awsize;
          wr.kind    <= s_axi_awburst;
          s_axi_bid  <= s_axi_awid;
          if s_axi_awvalid = '1' and awready = '1' then
            awready  <= '0';
            wr_state <= s_masks;
          end if;

        when s_masks =>
          p_masks(wr);
          wready     <= '1';
          wr_state   <= s_data;

        when s_data =>
          wr.address <= wr.start;
          wdata      <= s_axi_wdata;
          wstrb      <= s_axi_wstrb;
          if s_axi_wvalid = '1' then
            wready   <= '0';
            wr_state <= s_word;
          end if;

        when s_word =>
          strobe     := wstrb(4*f_word(wr.address)+3 downto 4*f_word(wr.address));
          axil_wdata <= wdata(32*f_word(wr.address)+31 downto 32*f_word(wr.address));
          axil_wstrb <= strobe;
          if strobe /= "0000" then
            axil_awvalid <= '1';
            axil_wvalid  <= '1';
            wr_state     <= s_access;
          else
            wr_state     <= s_next;
          end if;

        when s_access =>
          if i_axil.awready = '1' then
            axil_awvalid <= '0';
          end if;
          if i_axil.wready = '1' then
            axil_wvalid <= '0';
          end if;
          if i_axil.bvalid = '1' then
            wr_failed <= wr_failed or i_axil.bresp(1);
            wr_state  <= s_next;
          end if;

        when s_next =>
          if not f_last_word(wr) then
            wr.address(t_offset'range) <= wr.address(t_offset'range) + 4;
            wr_state    <= s_word;
          elsif wr.beats /= 0 then
            wr.beats    <= wr.beats - 1;
            wr.start    <= f_next_beat(wr);
            wready      <= '1';
            wr_state    <= s_data;
          else
            s_axi_bresp <= f_response(wr_failed);
            bvalid      <= '1';
            wr_state    <= s_answer;
          end if;

        when s_answer =>
          if s_axi_bready = '1' then
            bvalid   <= '0';
            wr_state <= s_address;
          end if;
      end case;

      if i_reset = '1' then
        wr_state     <= s_address;
        awready      <= '0';
        wready       <= '0';
        bvalid       <= '0';
        axil_awvalid <= '0';
        axil_wvalid  <= '0';
      end if;
    end if;
  end process;

  ------------------------------------------------------------------------------
  -- Reads
  ------------------------------------------------------------------------------
  process (i_clk)
  begin
    if rising_edge(i_clk) then
      case rd_state is
        when s_address =>
          arready    <= '1';
          rd_failed  <= '0';
          rd.start   <= unsigned(s_axi_araddr);
          rd.address <= unsigned(s_axi_araddr);
          rd.beats   <= unsigned(s_axi_arlen);
          rd.size    <= s_axi_arsize;
          rd.kind    <= s_axi_arburst;
          s_axi_rid  <= s_axi_arid;
          if s_axi_arvalid = '1' and arready = '1' then
            arready  <= '0';
            rd_state <= s_masks;
          end if;

        when s_masks =>
          p_masks(rd);
          axil_arvalid <= '1';
          rd_state     <= s_access;

        when s_access =>
          if i_axil.arready = '1' then
            axil_arvalid <= '0';
          end if;
          if i_axil.rvalid = '1' then
            rd_failed <= rd_failed or i_axil.rresp(1);
            for k in 0 to c_words-1 loop
              if k = f_word(rd.address) then
                s_axi_rdata(32*k+31 downto 32*k) <= i_axil.rdata when i_axil.rresp(1) = '0' else (others => '1');
              end if;
            end loop;
            rd_state <= s_next;
          end if;

        when s_next =>
          if not f_last_word(rd) then
            rd.address(t_offset'range) <= rd.address(t_offset'range) + 4;
            axil_arvalid <= '1';
            rd_state     <= s_access;
          else
            s_axi_rresp  <= f_response(rd_failed);
            s_axi_rlast  <= '1' when rd.beats = 0 else '0';
            rvalid       <= '1';
            rd_state     <= s_answer;
          end if;

        when s_answer =>
          if s_axi_rready = '1' then
            rvalid       <= '0';
            rd_failed    <= '0';
            rd.beats     <= rd.beats - 1;
            rd.start     <= f_next_beat(rd);
            rd.address   <= f_next_beat(rd);
            if s_axi_rlast = '1' then
              rd_state     <= s_address;
            else
              axil_arvalid <= '1';
              rd_state     <= s_access;
            end if;
          end if;
      end case;

      if i_reset = '1' then
        rd_state     <= s_address;
        arready      <= '0';
        rvalid       <= '0';
        axil_arvalid <= '0';
      end if;
    end if;
  end process;

end architecture;
