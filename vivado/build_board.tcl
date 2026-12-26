# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Synthesizes, places and routes the top level for a board, and writes its bitstream. scripts/build_board.py starts it, gives
# it the list of sources, and judges the reports.
#
#   vivado -mode batch -source build_board.tcl -tclargs <part> <top> <threads> <file with the sources> <constraints> [<generic>=<value> ...]
#
# All results go to the current directory.

lassign $argv part top threads source_list constraints
set generics [lrange $argv 5 end]
source [file dirname [file normalize [info script]]]/steps.tcl

start_project $part $threads
set sources [read_sources $source_list]
read_xdc $constraints
read_entity_constraints $sources

step synth_design -top $top -part $part -generic $generics
write_checkpoint -force post_synth.dcp
implement
report_power -file power.rpt
report_io -file io.rpt
step write_bitstream -force -bin_file $top.bit

close [open finished.txt w]
