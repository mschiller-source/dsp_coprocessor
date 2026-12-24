# parameterize_test and output_file_path are adapted from SiriusHDL:
#   Copyright (C) 2024 Associated Universities, Inc. Washington DC, USA.
#   SPDX-License-Identifier: BSD-3-Clause, see licenses/siriushdl-BSD-3-Clause.txt
# The rest:
#   Copyright (c) 2026, Matthew Schiller
#   SPDX-License-Identifier: BSD-2-Clause
"""Helpers for the cocotb testbenches"""
import asyncio
import logging
import os
import random
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, Timer

from dsp_coproc_python.packet_1_0 import MAX_HOPS, Destination, Hop, MemoryFormat, PacketHeader, Tsf, Tsi

CLOCK_NS = 4  # 250 MHz, the clock the design is for
LONG = os.environ.get("DSP_COPROC_LONG_TESTS") == "1"
# Simulated time after which a test fails. Without it a design that never stops, or never answers,
# would keep the test running for ever. The longest test takes 0.4 ms.
LIMIT_MS = 6 if LONG else 2.5
LOG_BUSES = os.environ.get("DSP_COPROC_LOG_BUSES") == "1"
BUSES = ("s_axil", "s_axis", "m_axis", *(f"{side}{number}_axis" for side in "sm" for number in range(16)))


def parameterize_test(coroutine, test_name, *args, **kwargs):
    """Make a cocotb test named test_name of coroutine(dut, *args, **kwargs), in the calling module.

    Use this in place of vcst.utils.parameterize_test. It does the same and also ends every test on
    a timer: GHDL ignores a request to finish that cocotb makes from a value change callback, which
    is where a test ends whose last await was for a clock edge. The simulation then never returns.
    A test that has not ended after LIMIT_MS of simulated time fails.
    """
    module_globals = sys._getframe(1).f_globals
    if test_name in module_globals:
        raise ValueError(f"{test_name} is already defined in {module_globals['__name__']}")

    async def test_helper(dut):
        result = None
        try:
            await coroutine(dut, *args, **kwargs)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # a failure, or the exception of cocotb.pass_test
            result = exc
        await Timer(1, unit="ns")
        if result is not None:
            raise result

    # cocotb reports __qualname__ and selects by name: make them the same
    test_helper.__name__ = test_name
    test_helper.__qualname__ = test_name
    test_helper.__module__ = module_globals["__name__"]
    test = cocotb.test(timeout_time=LIMIT_MS, timeout_unit="ms")(test_helper)
    module_globals[test_name] = test
    return test


def output_file_path(filename) -> str:
    """The path for a file a test writes: in the folder of the test that is running

    All simulators run in the folder that run.py was started from. VCST puts the results file of cocotb
    in the folder of the test.
    """
    return os.path.join(os.path.dirname(os.environ.get("COCOTB_RESULTS_FILE", "")), filename)


async def start_clock_and_reset(dut, cycles: int = 5) -> None:
    """Start i_clk and hold i_reset for some cycles. Call it before making AXI bus objects.

    It also keeps the bus objects from logging each transfer. This was nine tenths of the output of all tests,
    and GitLab does not read a test report of more than 30 MB.
    """
    if not LOG_BUSES:
        for bus in BUSES:
            logging.getLogger(f"cocotb.{dut._name}.{bus}").setLevel(logging.WARNING)
    dut.i_reset.value = 1
    Clock(dut.i_clk, CLOCK_NS, unit="ns").start()
    await ClockCycles(dut.i_clk, cycles)
    dut.i_reset.value = 0


def random_pauses(probability: float, rng: random.Random):
    """A pause generator for the AXI stream models of cocotbext-axi"""
    while True:
        yield rng.random() < probability


def random_header(rng: random.Random, max_settings: int = 6, **fields) -> PacketHeader:
    """A header with random content that is valid for the hardware. fields replace random ones."""
    num_hops = rng.randint(1, MAX_HOPS)
    hops = [Hop(block_id, settings=tuple(rng.getrandbits(64) for _ in range(rng.randint(0, max_settings))))
            for block_id in rng.sample(range(256), num_hops)]
    entry = Destination(rng.randrange(num_hops), bool(rng.getrandbits(1)))
    # Connect random outputs to inputs of later hops, each input at most once
    inputs = [Destination(hop, second) for hop in range(num_hops) for second in (False, True)]
    inputs.remove(entry)
    rng.shuffle(inputs)
    for index, hop in enumerate(hops):
        for output in ("first_output", "second_output"):
            later = [destination for destination in inputs if destination.hop > index]
            if later and rng.random() < 0.7:
                setattr(hop, output, later[0])
                inputs.remove(later[0])
    values = dict(hops=hops,
                  entry=entry,
                  memory_format=rng.choice(list(MemoryFormat)),
                  memory_format_out=rng.choice(list(MemoryFormat)),
                  source_is_beam=bool(rng.getrandbits(1)),
                  source_id=rng.getrandbits(16),
                  tag=rng.getrandbits(32),
                  tsi=Tsi(rng.getrandbits(2)),
                  tsf=Tsf(rng.getrandbits(2)),
                  time_integer=rng.getrandbits(32),
                  time_fraction=rng.getrandbits(64),
                  frequency=rng.getrandbits(64) - (1 << 63),
                  sample_rate=rng.getrandbits(64) - (1 << 63),
                  num_samples=rng.getrandbits(64))
    return PacketHeader(**{**values, **fields})
