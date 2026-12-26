# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Timing of the way through the RAM of fifo_async_1_0, from the clock that writes it to the register that
# the other clock reads it with. For every instance, as sync_bits_1_0.xdc, which is for the pointers:
#
#   read_xdc -ref fifo_async_1_0 fifo_async_1_0.xdc
#   set_property PROCESSING_ORDER LATE [get_files fifo_async_1_0.xdc]
#
# A word is read at the earliest three clocks of i_clk_out after it was written, because its number has to go
# through three registers first. One clock of these is enough for the RAM.
#
# An instance whose data nobody reads has no RAM left, hence -quiet. If the constraint were missing where there is
# a RAM, build_ooc.py would find paths between two clocks without one.

set period_out [get_property -quiet -min PERIOD [get_clocks -quiet -of_objects [get_pins -quiet {o_data_reg[*]/C}]]]

set_max_delay -quiet -datapath_only -from [get_pins -quiet ram_reg*/*/CLK] -to [get_cells -quiet {o_data_reg[*]}] $period_out
