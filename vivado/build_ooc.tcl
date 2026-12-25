# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Synthesizes, places and routes one block out of context: on its own, without pins and without the
# processor. scripts/build_ooc.py starts it, gives it the list of sources, and judges the reports.
#
#   vivado -mode batch -source build_ooc.tcl -tclargs <part> <top> <threads> <file with the sources> [<generic>=<value> ...]
#
# The sources are VHDL, and constraints for every instance of one entity, which have its name. clocks.xdc
# with the clocks has to be in the current directory. All results go there too.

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
create_project -in_memory -part $part
# A generic that the block does not have, which is only a warning otherwise. Such rules belong to the project.
set_msg_config -id {Synth 8-3819} -new_severity ERROR
# A block with one clock has none of the entities that the constraints for crossings are for. If one of them were
# missing where there are two clocks, build_ooc.py would find the paths without a constraint.
set_msg_config -id {Designutils 20-1281} -new_severity INFO

set handle [open $source_list]
set sources [split [string trim [read $handle]] \n]
close $handle
read_vhdl -vhdl2008 -library dsp_coproc [lsearch -all -inline $sources *.vhd]
read_xdc -mode out_of_context clocks.xdc
read_xdc -mode out_of_context -unmanaged $here/ooc.xdc
foreach source [lsearch -all -inline $sources *.xdc] {
    read_xdc -ref [file rootname [file tail $source]] $source
    # They ask for the periods of the clocks
    set_property PROCESSING_ORDER LATE [get_files $source]
}

# Moves cells of the paths that are still too long, and routes them again
proc phys_opt_after_route {} {
    phys_opt_design
}

step synth_design -top $top -part $part -mode out_of_context -generic $generics
write_checkpoint -force post_synth.dcp

step opt_design
step place_design
step phys_opt_design
step route_design
# From one version to the next the slack goes up and down a little. What misses by that little can be repaired here.
if {[get_property SLACK [get_timing_paths -setup]] < 0} {
    step phys_opt_after_route
}
write_checkpoint -force post_route.dcp

report_utilization -file utilization.rpt
report_utilization -hierarchical -hierarchical_depth 3 -file utilization_by_block.rpt
report_timing_summary -check_timing_verbose -max_paths 10 -unique_pins -file timing_summary.rpt
report_route_status -file route_status.rpt
report_drc -file drc.rpt
report_methodology -file methodology.rpt
report_cdc -file cdc.rpt
report_cdc -details -file cdc_details.rpt
report_bus_skew -file bus_skew.rpt

# The clocks of the registers that each port goes to or comes from. report_cdc leaves out all ports.
set handle [open ports.txt w]
foreach port [filter [get_ports] {NAME !~ i_clk*}] {
    set clocks {}
    foreach clock [get_clocks] {
        set way [expr {[get_property DIRECTION $port] eq "IN" ? [list -from $port -to $clock] : [list -from $clock -to $port]}]
        if {[llength [get_timing_paths -quiet {*}$way]]} {lappend clocks $clock}
    }
    puts $handle "$port $clocks"
}
close $handle

# The build came to its end. Vivado's own count of messages is no use: it starts again with every step.
close [open finished.txt w]
