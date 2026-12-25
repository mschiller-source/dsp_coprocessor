# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Constraints for building a block out of context, see build_ooc.tcl, which reads this file as Tcl
# (read_xdc -unmanaged). The clocks come before it, from clocks.xdc: build_ooc.py writes that for the
# clocks that the block has. Between two clocks there are constraints next to what crosses there, such
# as ip/sync_bits/hdl/sync_bits_1_0.xdc.

# Where the clocks will come from: buffers next to a clock manager. Vivado cannot work out the clock
# skew inside the block without it.
set sites {BUFGCE_X0Y24 BUFGCE_X0Y25}

# A port gets a constraint for every clock, because nothing here says which one it belongs to. That would hide
# a port that a register of the wrong clock uses, so build_ooc.tcl writes down the clocks that use each port.
foreach clock [get_clocks] site $sites {
    if {$clock eq ""} break
    set_property HD.CLK_SRC $site [get_ports -of_objects $clock]

    # The logic between a port and the first or last register may take half a clock, which leaves the
    # other half for whatever the port will be connected to. The wire at the port itself counts as 0 ns,
    # because nothing says where it will come from. So a port that goes to many places looks better here
    # than it is, and its signal should start at a register inside the block.
    set half [expr {[get_property PERIOD $clock] / 2}]
    set_max_delay -datapath_only $half -from [filter [all_inputs] {NAME !~ i_clk*}] -to $clock
    set_max_delay -datapath_only $half -from $clock -to [all_outputs]
}
