# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The channelizer: one wide stream in, some narrow ones out, one after the other in blocks. For the FPGA of a radio, so that USB only has to
carry the bands that somebody wants

    channelizer = Channelizer(61.44e6, [Channel(-7.08e6, 4, 1), Channel(-21.402e6, 12, 2), Channel(19.21875e6, 6, 1)])
    blocks = channelizer.model(i, q)            # what the hardware gives, bit for bit
    parts = channelizer.split(blocks[0])        # the samples of each channel
    blocks = channelizer.model(i, q, [(5000, steps)])   # with other steps of the oscillators from wide sample 5000 on

Each channel has an oscillator, a multiplier and a decimating FIR of its own. The channels together have 1 / total_decimation of the rate of the
wide stream, a whole number, so for the software of the radio they are an ordinary stream of samples.

A block begins at every multiple of `period` wide samples, counted from the reset of the hardware, whether somebody listens or not. So after a gap
all channels are still in step, and the phases of the oscillators go on. Sample n of a channel in block m belongs to the wide sample
m * period + n * decimation - 0.5, for all channels alike: filters of the same shape have the same delay in results.

The wide samples can come with any pauses. That changes when the results come, but not what they are.
"""
from math import floor
from typing import NamedTuple, Sequence

import numpy as np

from dsp_coproc_python.blocks_1_0 import TURN, Nco
from dsp_coproc_python.fir_coefficients_1_0 import low_pass, quantize_fir
from dsp_coproc_python.model_1_0 import _filtered, nco_sincos, shift_round

SAMPLE_WIDTH = 16
MIXED_WIDTH = 24     # behind the multiplier: two of them added are the 25 bits of a DSP48E1. 1.0 is 2**22, so nothing saturates here
RESULT_WIDTH = 27    # of the FIR
PIPELINE = 60        # clocks, see `delay`


class Channel(NamedTuple):
    frequency: float  # Hz, from the center of the wide stream to that of the channel
    decimation: int
    gain: int = 0     # bits by which the results get larger: the noise gets less with the bandwidth


class Channelizer:
    def __init__(self, rate: float, channels: Sequence[Channel], block: int = 640, num_dsps: int = 32):
        """block: samples of the channel with the lowest rate in each block"""
        self.rate, self.channels, self.block, self.num_dsps = rate, tuple(channels), block, num_dsps
        slowest = max(channel.decimation for channel in self.channels)
        self.period = block * slowest  # wide samples
        if any(slowest % channel.decimation for channel in self.channels):
            raise ValueError("the largest decimation has to be a multiple of the others")
        self.counts = [self.period // channel.decimation for channel in self.channels]
        self.samples = sum(self.counts)  # in each block, of all channels
        self.total_decimation, rest = divmod(self.period, self.samples)
        if rest:
            raise ValueError("the channels together do not have a whole part of the wide stream's rate")
        # What is read from a buffer must not have been written over yet, see channelizer_1_0.vhd
        read = 0
        for channel, count in zip(self.channels, self.counts):
            ahead = (num_dsps - 1) * (slowest - channel.decimation) + slowest + 16
            for sample in (0, count - 1):
                if (read + sample) * self.total_decimation >= self.period - ahead + sample * channel.decimation:
                    raise ValueError(f"blocks of {block} are too short for these channels")
            read += count
        self.steps = [Nco.tuned(-channel.frequency, rate).phase_step % (1 << 48) for channel in self.channels]
        self.filters = [quantize_fir(low_pass(channel.decimation, num_dsps), channel.decimation, num_dsps) for channel in self.channels]

    @property
    def delay(self) -> int:
        """Clocks from the first wide sample of a block, at the input, to the first sample of this block at the output, with a sample in every
        clock. With pauses the first sample of block m comes PIPELINE + 1 clocks after wide sample (m + 1) * period + num_dsps * slowest - 1"""
        slowest = max(channel.decimation for channel in self.channels)
        return self.period + self.num_dsps * slowest + PIPELINE

    def spare_clocks(self, pace: float, clocks: float, place: int = 0) -> int:
        """How many clocks the reading of a block can wait in all, from its sample `place` on, before samples get lost

        pace: clocks for each sample at the output, g_pace. clocks: for each wide sample. Below 0 it is too slow without waiting.
        Each sample has to be read before that of the next block but one is written in its place, and all of them before the next block is there.
        """
        behind = self.num_dsps * max(channel.decimation for channel in self.channels)  # wide samples from the end of a block to the reading
        spare, first = self.period * clocks - 1 - (self.samples - 1) * pace, 0
        for channel, count in zip(self.channels, self.counts):
            for sample in {max(0, place - first), count - 1} if place < first + count else ():
                written = self.period + channel.decimation * (self.num_dsps + 1 + sample) - behind
                spare = min(spare, written * clocks - 2 - (first + sample) * pace)
            first += count
        return floor(spare)

    def phases(self, count: int, changes=None) -> list:
        """The phases of the oscillators of all channels at so many wide samples since the reset. Such a phase is that of the sample before it
        plus the step that was in use there, so it does not jump at a change."""
        result = []
        for channel, first_step in enumerate(self.steps):
            steps = np.full(count, first_step % TURN, np.uint64)
            for number, others in sorted(changes or (), key=lambda change: change[0]):
                steps[number:] = others[channel] % TURN
            # Modulo 2**64, of which TURN is a divisor
            result.append((np.cumsum(steps, dtype=np.uint64) - steps) % np.uint64(TURN))
        return result

    def results(self, i, q, changes=None) -> list:
        """(I, Q, any saturated) of each channel, from the wide stream since the reset. Without the first 2 * num_dsps results, which would need
        samples from before it. The next one is result 2 * num_dsps, and block m begins with result m * count + num_dsps - 1.

        changes: [(number of a wide sample, the steps of all channels from it on), ...]. Before the first one they are self.steps"""
        i, q = (np.asarray(part, np.int64) for part in (i, q))
        every = []
        for channel, phases, (half, shift) in zip(self.channels, self.phases(len(i), changes), self.filters):
            cosine, sine = nco_sincos(phases)
            taps, parts, saturated = np.concatenate([half, half[::-1]]), [], False
            for product in (i * cosine - q * sine, i * sine + q * cosine):
                mixed, _ = shift_round(product, 10, MIXED_WIDTH)
                result = _filtered(mixed, taps, channel.decimation)[2 * self.num_dsps:]
                result, wide = shift_round(result, 17 + shift, RESULT_WIDTH)
                result, narrow = shift_round(result, 7 - channel.gain, SAMPLE_WIDTH)
                parts.append(result)
                saturated = saturated or wide or narrow
            every.append((*parts, saturated))
        return every

    def model(self, i, q, changes=None) -> np.ndarray:
        """The whole blocks that come out, from block 1 on, one in each row: complex numbers with parts of 16 bits. Block 0 has no beginning.
        changes: see `results`"""
        channels = []
        for (part_i, part_q, _), count in zip(self.results(i, q, changes), self.counts):
            first = count + self.num_dsps - 1 - 2 * self.num_dsps  # of block 1
            whole = max(0, (len(part_i) - first) // count)
            channels.append((part_i + 1j * part_q)[first:first + whole * count].reshape(whole, count))
        whole = min(len(channel) for channel in channels)
        return np.concatenate([channel[:whole] for channel in channels], axis=1)

    def split(self, block: np.ndarray) -> list:
        """The samples of each channel, from those of a block, or of an array with one in each row"""
        return np.split(block, np.cumsum(self.counts)[:-1], axis=-1)


def gnss_channelizer(block: int = 640) -> Channelizer:
    """All of L1 from a radio with 61.44 MSPS around 1582.5 MHz: GPS, Galileo and BeiDou B1C with 15.36 MSPS, BeiDou B1I with 5.12, GLONASS with
    10.24. Together these are 30.72 MSPS, exactly half."""
    from dsp_coproc_python.gnss.front_end_1_0 import BANDS
    rate, center = 61.44e6, 1582.5e6
    return Channelizer(rate, [Channel(band.center - center, band.decimation, band.gain) for band in BANDS], block)


def vhdl_package(channelizer: Channelizer) -> str:
    """ip/channelizer/hdl/pkg_channelizer_1_0.vhd, see scripts/generate_channelizer.py"""
    lines = [f"    ({channel.decimation:2}, {channel.gain}, {shift:2}, x\"{step:012X}\")"
             for channel, step, (_, shift) in zip(channelizer.channels, channelizer.steps, channelizer.filters)]
    comments = [f"  -- {channel.frequency / 1e6:+.6f} MHz, {channelizer.rate / channel.decimation / 1e6:g} MSPS" for channel in channelizer.channels]
    table = ",\n".join(lines).split("\n")
    channels = "\n".join(line + comment for line, comment in zip(table, comments))
    values = [int(value) for half, _ in channelizer.filters for value in half]
    rows = ["    " + ", ".join(f"{value:6}" for value in values[k:k + 12]) for k in range(0, len(values), 12)]
    return _PACKAGE.format(rate=f"{channelizer.rate / 1e6:g}", last=len(lines) - 1, channels=channels, total=channelizer.total_decimation,
                           num_dsps=channelizer.num_dsps, high=len(values) - 1, coefficients=",\n".join(rows))


_PACKAGE = """\
--------------------------------------------------------------------------------
-- DSP Coprocessor
--
-- Unit name:   pkg_channelizer_1_0
-- Description: The channels of the channelizer, for a wide stream with {rate} MSPS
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

  constant c_channels         : t_channels(0 to {last}) := (
{channels}
  );

  -- All channels together have 1/{total} of the rate of the wide stream
  constant c_total_decimation : positive := {total};

  -- For I, and the same number for Q, of each channel
  constant c_num_dsps         : positive := {num_dsps};

  -- The first half of the coefficients of each channel, c_num_dsps * decimation of them, one channel after the other
  constant c_coefficients     : integer_vector(0 to {high}) := (
{coefficients}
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
"""

