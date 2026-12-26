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
source $here/steps.tcl

start_project $part $threads
set sources [read_sources $source_list]
read_xdc -mode out_of_context clocks.xdc
read_xdc -mode out_of_context -unmanaged $here/ooc.xdc
read_entity_constraints $sources

step synth_design -top $top -part $part -mode out_of_context -generic $generics
write_checkpoint -force post_synth.dcp
implement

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
