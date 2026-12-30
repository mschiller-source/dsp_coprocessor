# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The VHDL sources of every block, for run.py"""
from pathlib import Path

SOURCES = [
    "ip/pkg_dsp_coproc/hdl/*.vhd",
    "ip/pkg_sine/hdl/*.vhd",
    "ip/axis_skidbuffer/hdl/*.vhd",
    "ip/fifo_sync/hdl/*.vhd",
    "ip/sync_bits/hdl/*.vhd",
    "ip/sync_handshake/hdl/*.vhd",
    "ip/fifo_async/hdl/*.vhd",
    "ip/pkt_settings/hdl/*.vhd",
    "ip/shift_round/hdl/*.vhd",
    "ip/pkt_shell/hdl/*.vhd",
    "ip/pkt_router/hdl/*.vhd",
    "ip/axil_decoder/hdl/*.vhd",
    "ip/axil_async/hdl/*.vhd",
    "ip/axi_to_axil/hdl/*.vhd",
    "ip/axil_fpga_version/hdl/*.vhd",
    "ip/axi_sgdma/hdl/*.vhd",
    "ip/dsp_coproc_loopback/hdl/*.vhd",
    "ip/pkt_complex_mult/hdl/*.vhd",
    "ip/pkt_coeff_memory/hdl/*.vhd",
    "ip/pkt_fft/hdl/*.vhd",
    "ip/pkt_nco/hdl/*.vhd",
    "ip/pkt_fir/hdl/*.vhd",
    "ip/channelizer/hdl/*.vhd",
    "ip/pkt_cfar/hdl/*.vhd",
    "ip/pkt_resampler/hdl/*.vhd",
    "ip/clock_correction/hdl/*.vhd",
    "ip/fpga_version_registers/hdl/*.vhd",
    "ip/fpga_sensors/hdl/*.vhd",
    "ip/pkt_tracker/hdl/*.vhd",
    "ip/dsp_coproc/hdl/*.vhd",
    "ip/pkg_kr260/hdl/*.vhd",
    "ip/kr260/hdl/*.vhd",
]


def add_sources(library, root: Path) -> None:
    for pattern in SOURCES:
        library.add_source_files(root / pattern)
