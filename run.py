#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Runs the testbenches with VUnit and VCST, see "Running the testbenches" in README.md"""
import os
import sys
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# For this script, and for the cocotb tests, which Python runs inside the simulator
sys.path.insert(0, str(ROOT))
os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH")]))

from vcst import VCST  # noqa: E402
from vunit import VUnitCLI  # noqa: E402

from dsp_coproc_python import (tb_axi_sgdma_two_clocks_1_0, tb_axi_to_axil_1_0, tb_axil_decoder_1_0,  # noqa: E402
                               tb_axil_fpga_version_1_0, tb_channelizer_1_0, tb_clock_correction_1_0, tb_dsp_coproc_1_0, tb_dsp_coproc_loopback_1_0,
                               tb_fifo_async_1_0, tb_fifo_sync_1_0, tb_fpga_sensors_1_0, tb_fpga_version_registers_1_0, tb_kr260_1_0,
                               tb_pkt_cfar_1_0, tb_pkt_coeff_memory_1_0, tb_pkt_complex_mult_1_0, tb_pkt_fft_1_0,
                               tb_pkt_fir_1_0, tb_pkt_nco_1_0, tb_pkt_resampler_1_0, tb_pkt_settings_1_0,
                               tb_pkt_tracker_1_0, tb_resampler_stream_1_0, tb_shift_round_1_0, tb_sync_handshake_1_0)
from dsp_coproc_python.compile_dsp_coproc import add_sources  # noqa: E402
from dsp_coproc_python.plot_results_1_0 import draw_results  # noqa: E402
from dsp_coproc_python.questa_1_0 import end_stuck_questa  # noqa: E402

# The CI runs these at the same time, on several computers. A test belongs to the first part that one of its patterns matches. The tests of "signals" are the slow
# ones at the full size, up to 90 minutes each with GHDL: they are together so that they run side by side, and no other part waits for one of them
PARTS = {"signals": ("dsp_coproc_1_0.*gps_*", "dsp_coproc_1_0.*lfm_*", "dsp_coproc_1_0.*detected_echoes"),
         "coprocessor": ("dsp_coproc_1_0.*", "dsp_coproc_loopback*"),
         "dma": ("axi_sgdma*",),
         "power_saving": ("clock_correction*power_saving*",),
         "correction": ("clock_correction*",),
         "radio": ("channelizer*", "resampler_stream*", "fpga_sensors*", "fpga_version_registers*"),
         "blocks": ("*",)}

cli = VUnitCLI()
cli.parser.add_argument("--known-failures", action="store_true",
                        help="also run the tests that show a known, open problem of a design")
cli.parser.add_argument("--update-timing", action="store_true",
                        help='with "*.timing": write the timing diagrams of the documentation and do not compare them')
cli.parser.add_argument("--long", action="store_true",
                        help="run the tests that take more than 45 minutes each, and only them. Otherwise they are left out")
cli.parser.add_argument("--part", choices=PARTS, help="run only this part of the tests. All parts together are all tests")
args = cli.parse_args()
args.without_attributes = list(args.without_attributes or [])
if args.long:
    args.with_attributes = [*(args.with_attributes or []), ".long"]
else:
    args.without_attributes.append(".long")
if args.part:
    args.with_attributes = [*(args.with_attributes or []), f".part_{args.part}"]
if not args.known_failures:
    args.without_attributes.append(".known_failure")
# The cocotb tests run in the simulator and cannot see the option
os.environ["DSP_COPROC_UPDATE_TIMING"] = "1" if args.update_timing else "0"

vu = VCST.from_args(args=args)
lib = vu.add_library("dsp_coproc")
add_sources(lib, ROOT)


def add_tb(pattern: str) -> None:
    """VHDL testbenches, and VHDL wrappers of cocotb tests"""
    lib.add_source_files(ROOT / pattern)


def add_cocotb(module: str) -> None:
    """The cocotb tests in dsp_coproc_python/<module>.py"""
    vu.add_cocotb_testbench(str(ROOT / "dsp_coproc_python" / module))  # VCST wants no .py here


add_tb("ip/pkg_dsp_coproc/testbench/*.vhd")
add_tb("ip/pkg_kr260/testbench/*.vhd")  # models of what the FPGA has
add_tb("ip/pkt_router/testbench/*.vhd")
add_tb("ip/axil_decoder/testbench/*.vhd")
add_tb("ip/sync_handshake/testbench/*.vhd")
add_tb("ip/axil_async/testbench/*.vhd")
add_tb("ip/axi_to_axil/testbench/*.vhd")
add_tb("ip/axil_fpga_version/testbench/*.vhd")
add_tb("ip/axi_sgdma/testbench/*.vhd")
add_tb("ip/pkt_complex_mult/testbench/*.vhd")
add_tb("ip/pkt_coeff_memory/testbench/*.vhd")
add_tb("ip/pkt_fft/testbench/*.vhd")
add_tb("ip/pkt_nco/testbench/*.vhd")
add_tb("ip/pkt_fir/testbench/*.vhd")
add_tb("ip/pkt_cfar/testbench/*.vhd")
add_tb("ip/pkt_resampler/testbench/*.vhd")
add_tb("ip/pkt_tracker/testbench/*.vhd")
add_tb("ip/clock_correction/testbench/*.vhd")
add_cocotb("cocotb_pkg_dsp_coproc_1_0")
add_cocotb("cocotb_axis_skidbuffer_1_0")
add_cocotb("cocotb_fifo_sync_1_0")
tb_fifo_sync_1_0.setup(lib)
add_cocotb("cocotb_sync_reset_1_0")
add_cocotb("cocotb_sync_handshake_1_0")
tb_sync_handshake_1_0.setup(lib)
add_cocotb("cocotb_sync_handshake_resets_1_0")
add_cocotb("cocotb_fifo_async_1_0")
tb_fifo_async_1_0.setup(lib)
add_cocotb("cocotb_axil_decoder_1_0")
tb_axil_decoder_1_0.setup(lib)
add_cocotb("cocotb_axil_async_1_0")
add_cocotb("cocotb_axi_to_axil_1_0")
tb_axi_to_axil_1_0.setup(lib)
add_cocotb("cocotb_axil_fpga_version_1_0")
tb_axil_fpga_version_1_0.setup(lib, Path(args.output_path))
add_cocotb("cocotb_axis_crossbar_1_0")
add_cocotb("cocotb_pkt_router_1_0")
add_cocotb("cocotb_pkt_settings_1_0")
tb_pkt_settings_1_0.setup(lib)
add_cocotb("cocotb_axi_sgdma_pack_1_0")
add_cocotb("cocotb_dsp_coproc_loopback_1_0")
tb_dsp_coproc_loopback_1_0.setup(lib)
add_cocotb("cocotb_axi_sgdma_two_clocks_1_0")
tb_axi_sgdma_two_clocks_1_0.setup(lib)
add_cocotb("cocotb_shift_round_1_0")
tb_shift_round_1_0.setup(lib)
add_cocotb("cocotb_pkt_complex_mult_1_0")
tb_pkt_complex_mult_1_0.setup(lib)
add_cocotb("cocotb_pkt_coeff_memory_1_0")
tb_pkt_coeff_memory_1_0.setup(lib)
add_cocotb("cocotb_pkt_fft_1_0")
tb_pkt_fft_1_0.setup(lib)
add_cocotb("cocotb_pkt_nco_1_0")
tb_pkt_nco_1_0.setup(lib)
add_cocotb("cocotb_channelizer_1_0")
add_cocotb("cocotb_channelizer_registers_1_0")
tb_channelizer_1_0.setup(lib)
add_cocotb("cocotb_pkt_fir_1_0")
tb_pkt_fir_1_0.setup(lib)
add_cocotb("cocotb_power_db_1_0")
add_cocotb("cocotb_cordic_phase_1_0")
add_cocotb("cocotb_pkt_cfar_1_0")
tb_pkt_cfar_1_0.setup(lib)
add_cocotb("cocotb_pkt_resampler_1_0")
tb_pkt_resampler_1_0.setup(lib)
add_cocotb("cocotb_resampler_stream_1_0")
tb_resampler_stream_1_0.setup(lib)
add_cocotb("cocotb_clock_correction_1_0")
add_cocotb("cocotb_clock_correction_old_1_0")
tb_clock_correction_1_0.setup(lib)
add_cocotb("cocotb_fpga_version_registers_1_0")
tb_fpga_version_registers_1_0.setup(lib, Path(args.output_path))
add_cocotb("cocotb_fpga_sensors_1_0")
tb_fpga_sensors_1_0.setup(lib)
add_cocotb("cocotb_pkt_tracker_1_0")
tb_pkt_tracker_1_0.setup(lib)
add_cocotb("cocotb_dsp_coproc_1_0")
tb_dsp_coproc_1_0.setup(lib)
add_cocotb("cocotb_kr260_1_0")
tb_kr260_1_0.setup(lib, Path(args.output_path))

for bench in lib.get_test_benches():
    for test in bench.get_tests() or [bench]:
        name = bench.name if test is bench else f"{bench.name}.{test.name}"
        test.set_attribute(".part_" + next(part for part, patterns in PARTS.items() if any(fnmatchcase(name, pattern) for pattern in patterns)), None)

lib.set_sim_option("disable_ieee_warnings", True)
# Questa optimizes each design once, before its tests. Without this each test does it again, and tests
# that run at the same time wait for each other's lock on the library.
lib.set_sim_option("modelsim.three_step_flow", True)
lib.set_sim_option("modelsim.vopt_flags", ["-access=rw+/."])  # for tests that use signals inside a block
if os.environ.get("VUNIT_SIMULATOR") == "modelsim" and args.unique_sim:
    end_stuck_questa(Path(args.output_path) / "test_output")

vu.main(post_run=draw_results)
