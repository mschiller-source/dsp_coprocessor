# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Timing of the word in sync_handshake_1_0, from the register that holds it to the one that the other clock takes it with. For every
# instance, as sync_bits_1_0.xdc, which is for the flags:
#
#   read_xdc -ref sync_handshake_1_0 sync_handshake_1_0.xdc
#   set_property PROCESSING_ORDER LATE [get_files sync_handshake_1_0.xdc]     behind the file that makes the clocks
#
# A word is taken at the earliest three clocks of i_clk_out after it was written, because its flag has to go
# through three registers first. One clock of these is enough for the word.
#
# With several clocks on the pin, behind a BUFGMUX, the shortest period counts.

set period_out [get_property -min PERIOD [get_clocks -of_objects [get_pins {arrived_reg[*]/C}]]]

set_max_delay -datapath_only -from [get_cells {held_reg[*]}] -to [get_cells {arrived_reg[*]}] $period_out
