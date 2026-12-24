# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Synthesizes, places and routes one block out of context: on its own, without pins and without the
# processor. scripts/build_ooc.py starts it, gives it the list of sources, and judges the reports.
#
#   vivado -mode batch -source build_ooc.tcl -tclargs <part> <top> <threads> <file with the sources> [<generic>=<value> ...]
#
# All results go to the current directory.

lassign $argv part top threads source_list
set generics [lrange $argv 4 end]
set here [file dirname [file normalize [info script]]]

# Runs a step of the build, and notes in steps.txt that it ended and how many seconds it took
proc step {name args} {
    set start [clock seconds]
    $name {*}$args
    set handle [open steps.txt a]
    puts $handle "$name [expr {[clock seconds] - $start}]"
    close $handle
}

set_param general.maxThreads $threads
# A generic that the block does not have, which is only a warning otherwise
set_msg_config -id {Synth 8-3819} -new_severity ERROR
create_project -in_memory -part $part

set handle [open $source_list]
set sources [split [string trim [read $handle]] \n]
close $handle
read_vhdl -vhdl2008 -library dsp_coproc $sources
read_xdc -mode out_of_context $here/ooc.xdc

step synth_design -top $top -part $part -mode out_of_context -generic $generics
write_checkpoint -force post_synth.dcp

step opt_design
step place_design
step phys_opt_design
step route_design
write_checkpoint -force post_route.dcp

report_utilization -file utilization.rpt
report_utilization -hierarchical -hierarchical_depth 3 -file utilization_by_block.rpt
report_timing_summary -check_timing_verbose -max_paths 10 -unique_pins -file timing_summary.rpt
report_route_status -file route_status.rpt
report_drc -file drc.rpt
report_methodology -file methodology.rpt

# Last, so that it also stands for "the build came to its end"
set handle [open messages.txt w]
puts $handle "errors [get_msg_config -severity ERROR -count]"
puts $handle "critical_warnings [get_msg_config -severity {CRITICAL WARNING} -count]"
puts $handle "warnings [get_msg_config -severity WARNING -count]"
close $handle
