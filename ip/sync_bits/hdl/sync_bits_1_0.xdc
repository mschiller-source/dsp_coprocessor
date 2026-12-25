# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Timing of the way from one clock to the other in sync_bits_1_0. For Vivado this file belongs to every
# instance of that entity:
#
#   read_xdc -ref sync_bits_1_0 sync_bits_1_0.xdc
#   set_property PROCESSING_ORDER LATE [get_files sync_bits_1_0.xdc]     behind the file that makes the clocks
#
# All bits arrive within one clock of the faster side. So of a number in gray code, which changes one bit
# per clock, the other side sees the value before or after a change, and never a mixture of two changes. And
# what one side does later the other side does not see earlier.

# From the registers and not from the ports: with the same clock on both sides Vivado has only one of these
set period_in  [get_property -min PERIOD [get_clocks -of_objects [get_pins {source_reg[*]/C}]]]
set period_out [get_property -min PERIOD [get_clocks -of_objects [get_pins {meta_reg[*]/C}]]]
set limit      [expr {min($period_in, $period_out)}]

set_max_delay -datapath_only -from [get_cells {source_reg[*]}] -to [get_cells {meta_reg[*]}] $limit
set_bus_skew -from [get_cells {source_reg[*]}] -to [get_cells {meta_reg[*]}] $limit
