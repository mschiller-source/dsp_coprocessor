# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Synthesizes, places and routes the top level for a board, and writes its bitstream. scripts/build_board.py starts it, gives
# it the list of sources, and judges the reports.
#
#   vivado -mode batch -source build_board.tcl -tclargs <part> <top> <threads> <file with the sources> <constraints> [<generic>=<value> ...]
#
# All results go to the current directory. The bitstream also has the commit in it, and version.mem has the same.

lassign $argv part top threads source_list constraints
set generics [lrange $argv 5 end]
set here [file dirname [file normalize [info script]]]
source $here/steps.tcl
source $here/fpga_version.tcl

start_project $part $threads
set sources [read_sources $source_list]
read_xdc $constraints
read_entity_constraints $sources

# Only the contents of a RAM: the logic, its place and its timing are the same for any commit
puts [write_fpga_version version.mem [file dirname $here] [list "[join [list $top {*}$generics]] for $part" "Vivado [version -short]"]]
lappend generics g_version_file=[file normalize version.mem]

step synth_design -top $top -part $part -generic $generics
write_checkpoint -force post_synth.dcp
implement
set_switching_activity -deassert_resets  ;# without this the estimate counts on resets that are active for a part of the time
report_power -file power.rpt
report_io -file io.rpt
step write_bitstream -force -bin_file $top.bit

close [open finished.txt w]
