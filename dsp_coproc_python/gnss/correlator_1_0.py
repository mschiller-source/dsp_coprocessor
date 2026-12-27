# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Correlator sums in floating point, and what goes into and comes out of a correlator

The loops only see Settings and sums, so the FPGA can take the place of this module.
"""
from typing import NamedTuple

import numpy as np

from dsp_coproc_python.gnss.samples_1_0 import Samples


class Settings(NamedTuple):
    first: int             # sample number
    count: int             # samples
    code_phase: float      # chips, at the first sample
    code_rate: float       # chips a second
    carrier_phase: float   # turns, at the first sample
    carrier: float         # Hz, next to the centre of the samples


def correlate(samples: Samples, replicas: np.ndarray, taps: tuple, settings: Settings) -> np.ndarray:
    """The mean of the samples times each replica, one value for each tap

    replicas: from Signal.replicas(), two values for each chip
    """
    n = np.arange(settings.count)
    x = samples.values[settings.first:settings.first + settings.count]
    turns = settings.carrier_phase + settings.carrier / samples.rate * n
    x = x * np.exp(-2j * np.pi * turns).astype(np.complex64)
    chips = settings.code_phase + settings.code_rate / samples.rate * n
    length = replicas.shape[1]
    sums = [np.dot(replicas[tap.code][np.floor((chips - tap.offset) * 2).astype(np.int64) % length], x) for tap in taps]
    return np.array(sums) / settings.count
