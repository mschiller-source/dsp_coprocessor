--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_channelizer_1_0
-- Description: The channels of the channelizer, for a wide stream with 61.44 MSPS
--
-- Made by scripts/generate_channelizer.py: do not change it here. The channels and their filters come from
-- dsp_coproc_python/channelizer_1_0.py.
--------------------------------------------------------------------------------
-- Copyright (c) 2026, Matthew Schiller
-- SPDX-License-Identifier: BSD-2-Clause
--------------------------------------------------------------------------------
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package pkg_channelizer_1_0 is

  type t_channel is record
    decimation   : positive;
    gain         : natural;                -- the results are 2**gain times as large
    shift        : natural;                -- of the coefficients, see fir_core_1_0
    phase_step   : unsigned(47 downto 0);  -- of the oscillator, for each wide sample. 2**48 is a full turn
  end record;
  type t_channels is array (natural range <>) of t_channel;

  constant c_channels         : t_channels(0 to 2) := (
    ( 4, 1,  2, x"1D8000000000"),  -- -7.080000 MHz, 15.36 MSPS
    (12, 2,  3, x"592CCCCCCCCD"),  -- -21.402000 MHz, 5.12 MSPS
    ( 6, 1,  2, x"AFEC00000000")  -- +19.218750 MHz, 10.24 MSPS
  );

  -- All channels together have 1/2 of the rate of the wide stream
  constant c_total_decimation : positive := 2;

  -- For I, and the same number for Q, of each channel
  constant c_num_dsps         : positive := 32;

  -- The first half of the coefficients of each channel, c_num_dsps * decimation of them, one channel after the other
  constant c_coefficients     : integer_vector(0 to 703) := (
         0,     -1,     -1,      0,      1,      2,      2,      1,     -1,     -4,     -5,     -2,
         3,      7,      9,      4,     -5,    -13,    -15,     -7,      8,     21,     24,     11,
       -12,    -33,    -37,    -17,     19,     50,     55,     25,    -28,    -73,    -80,    -36,
        40,    104,    113,     51,    -55,   -145,   -157,    -70,     76,    197,    212,     94,
      -102,   -263,   -282,   -125,    134,    346,    370,    163,   -174,   -449,   -478,   -211,
       224,    575,    610,    268,   -284,   -728,   -771,   -338,    357,    912,    964,    422,
      -445,  -1135,  -1197,   -523,    551,   1401,   1476,    643,   -677,  -1720,  -1809,   -788,
       829,   2103,   2211,    962,  -1011,  -2566,  -2697,  -1174,   1234,   3131,   3292,   1434,
     -1508,  -3832,  -4034,  -1760,   1855,   4724,   4986,   2182,  -2308,  -5899,  -6255,  -2752,
      2927,   7534,   8049,   3572,  -3839,  -9995, -10824,  -4880,   5342,  14216,  15805,   7356,
     -8376, -23428, -27785, -14108,  18182,  61560, 102721, 127720,      0,      0,      0,      0,
         0,     -1,     -1,     -1,     -1,      0,      0,      0,      0,      0,      1,      1,
         1,      1,      2,      2,      1,      1,      1,      0,      0,     -1,     -2,     -2,
        -3,     -3,     -3,     -3,     -3,     -2,     -2,     -1,      1,      2,      3,      4,
         5,      6,      6,      6,      5,      4,      3,      1,     -1,     -3,     -5,     -7,
        -9,    -10,    -10,    -10,     -9,     -7,     -5,     -2,      2,      5,      9,     12,
        15,     16,     17,     16,     15,     12,      8,      3,     -3,     -9,    -14,    -19,
       -23,    -25,    -26,    -25,    -23,    -18,    -12,     -4,      4,     13,     21,     29,
        34,     38,     39,     38,     34,     27,     17,      6,     -6,    -19,    -31,    -42,
       -50,    -55,    -57,    -55,    -48,    -38,    -25,     -9,      9,     27,     44,     59,
        71,     78,     80,     77,     68,     54,     35,     12,    -12,    -38,    -61,    -82,
       -98,   -108,   -111,   -106,    -93,    -74,    -47,    -17,     17,     51,     83,    111,
       133,    146,    150,    143,    126,     99,     64,     22,    -23,    -69,   -112,   -149,
      -178,   -195,   -200,   -190,   -167,   -131,    -84,    -29,     30,     90,    147,    196,
       233,    256,    261,    249,    218,    171,    110,     38,    -39,   -117,   -191,   -254,
      -302,   -331,   -338,   -321,   -282,   -221,   -142,    -49,     50,    151,    244,    325,
       386,    423,    431,    410,    359,    281,    180,     63,    -64,   -191,   -310,   -411,
      -488,   -534,   -545,   -517,   -453,   -354,   -227,    -79,     80,    240,    389,    516,
       612,    669,    681,    646,    565,    442,    283,     98,   -100,   -298,   -483,   -641,
      -760,   -830,   -845,   -802,   -701,   -547,   -350,   -122,    124,    369,    597,    792,
       938,   1024,   1042,    988,    863,    673,    431,    149,   -152,   -453,   -733,   -972,
     -1151,  -1256,  -1277,  -1210,  -1057,   -825,   -527,   -183,    186,    554,    896,   1188,
      1406,   1534,   1560,   1478,   1290,   1007,    643,    223,   -227,   -676,  -1093,  -1448,
     -1715,  -1871,  -1902,  -1802,  -1573,  -1227,   -784,   -272,    277,    824,   1333,   1766,
      2091,   2282,   2320,   2199,   1920,   1498,    958,    332,   -338,  -1007,  -1630,  -2160,
     -2559,  -2793,  -2841,  -2693,  -2353,  -1837,  -1175,   -408,    415,   1238,   2005,   2660,
      3153,   3444,   3507,   3328,   2910,   2274,   1456,    506,   -515,  -1540,  -2496,  -3316,
     -3936,  -4306,  -4391,  -4173,  -3655,  -2862,  -1836,   -639,    652,   1953,   3172,   4223,
      5025,   5511,   5634,   5369,   4716,   3703,   2382,    832,   -852,  -2560,  -4175,  -5579,
     -6665,  -7342,  -7539,  -7218,  -6372,  -5029,  -3254,  -1143,   1178,   3562,   5848,   7873,
      9479,  10527,  10905,  10538,   9395,   7494,   4904,   1744,  -1821,  -5584,  -9310, -12742,
    -15620, -17690, -18722, -18524, -16951, -13918,  -9406,  -3468,   3772,  12121,  21326,  31080,
     41040,  50841,  60108,  68481,  75627,  81259,  85147,  87131,      0,      0,      0,     -1,
         0,      0,      0,      1,      1,      2,      1,      1,     -1,     -2,     -3,     -3,
        -3,     -1,      1,      4,      5,      6,      5,      2,     -2,     -6,     -9,    -10,
        -8,     -3,      4,     10,     15,     17,     13,      5,     -6,    -16,    -24,    -26,
       -20,     -8,      8,     25,     36,     38,     30,     12,    -12,    -36,    -52,    -56,
       -43,    -17,     18,     51,     74,     79,     61,     24,    -25,    -72,   -103,   -109,
       -84,    -32,     34,     97,    140,    147,    113,     43,    -46,   -130,   -187,   -196,
      -150,    -57,     60,    172,    245,    256,    196,     75,    -78,   -223,   -317,   -331,
      -253,    -96,    100,    286,    406,    423,    322,    123,   -127,   -362,   -514,   -534,
      -406,   -154,    160,    454,    644,    668,    507,    192,   -200,   -565,   -800,   -829,
      -629,   -238,    247,    698,    987,   1022,    774,    293,   -303,   -857,  -1211,  -1253,
      -948,   -359,    371,   1048,   1480,   1530,   1158,    438,   -453,  -1279,  -1806,  -1866,
     -1412,   -534,    552,   1560,   2203,   2277,   1724,    653,   -675,  -1907,  -2696,  -2790,
     -2114,   -801,    830,   2348,   3324,   3446,   2616,    993,  -1031,  -2926,  -4153,  -4319,
     -3290,  -1254,   1307,   3723,   5310,   5549,   4251,   1630,  -1710,  -4909,  -7059,  -7444,
     -5759,  -2233,   2372,   6902,  10079,  10817,   8536,   3386,  -3692, -11078, -16770, -18787,
    -15619,  -6609,   7822,  26155,  45984,  64427,  78648,  86384
  );

  function f_coefficients(channel : natural) return integer_vector;

  -- The phase steps of all channels, that of channel 0 in the lowest bits
  function f_phase_steps return std_logic_vector;

  -- With so many samples of the slowest channel in each block, the buffers are read before they are written over
  function f_blocks_fit(block_length : positive) return boolean;

end package;

package body pkg_channelizer_1_0 is

  function f_coefficients(channel : natural) return integer_vector is
    variable first  : natural := 0;
    variable result : integer_vector(0 to c_num_dsps*c_channels(channel).decimation-1);
  begin
    for k in 0 to channel-1 loop
      first := first + c_num_dsps*c_channels(k).decimation;
    end loop;
    for k in result'range loop
      result(k) := c_coefficients(first + k);
    end loop;
    return result;
  end function;

  function f_phase_steps return std_logic_vector is
    variable result : std_logic_vector(48*c_channels'length-1 downto 0);
  begin
    for k in c_channels'range loop
      result(48*k+47 downto 48*k) := std_logic_vector(c_channels(k).phase_step);
    end loop;
    return result;
  end function;

  function f_blocks_fit(block_length : positive) return boolean is
    variable slowest : positive := 1;
    variable period  : positive;
    variable count   : positive;
    variable ahead   : natural;
    variable first   : natural := 0;  -- sample of the channel in the block
  begin
    for k in c_channels'range loop
      slowest := maximum(slowest, c_channels(k).decimation);
    end loop;
    period := block_length*slowest;
    for k in c_channels'range loop
      count := period/c_channels(k).decimation;
      ahead := (c_num_dsps - 1)*(slowest - c_channels(k).decimation) + slowest + 16;
      if count <= c_num_dsps + 1 or first*c_total_decimation + ahead >= period or
         (first + count - 1)*c_total_decimation + ahead >= period + (count - 1)*c_channels(k).decimation then
        return false;
      end if;
      first := first + count;
    end loop;
    return first*c_total_decimation = period;
  end function;

end package body;
