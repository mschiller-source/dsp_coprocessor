# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Constraints for building a block out of context, see build_ooc.tcl

# 250 MHz, D2 in docs/requirements.md
create_clock -name i_clk -period 4.000 [get_ports i_clk]

# Where the clock will come from: a buffer next to the processor. Vivado cannot work out the clock
# skew inside the block without it.
set_property HD.CLK_SRC BUFG_PS_X0Y72 [get_ports i_clk]

# The logic between a port and the first or last register may take half a clock, which leaves the
# other half for whatever the port will be connected to. The wire at the port itself counts as 0 ns,
# because nothing says where it will come from. So a port that goes to many places looks better here
# than it is, and its signal should start at a register inside the block.
set_max_delay -datapath_only 2.000 -from [filter [all_inputs] {NAME != i_clk}]
set_max_delay -datapath_only 2.000 -from [get_clocks i_clk] -to [all_outputs]
