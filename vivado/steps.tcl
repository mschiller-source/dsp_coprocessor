# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# What build_ooc.tcl and build_board.tcl have in common

# Runs a step of the build, and notes in steps.txt that it ended and how many seconds it took
proc step {name args} {
    set start [clock seconds]
    $name {*}$args
    set handle [open steps.txt a]
    puts $handle "$name [expr {[clock seconds] - $start}]"
    close $handle
}

proc start_project {part threads} {
    set_param general.maxThreads $threads
    create_project -in_memory -part $part
    # A generic that the block does not have, which is only a warning otherwise. Such rules belong to the project.
    set_msg_config -id {Synth 8-3819} -new_severity ERROR
    # A block with one clock has none of the entities that the constraints for crossings are for. If one of them were
    # missing where there are two clocks, build_ooc.py would find the paths without a constraint.
    set_msg_config -id {Designutils 20-1281} -new_severity INFO
}

proc read_sources {source_list} {
    set handle [open $source_list]
    set sources [split [string trim [read $handle]] \n]
    close $handle
    read_vhdl -vhdl2008 -library dsp_coproc [lsearch -all -inline $sources *.vhd]
    return $sources
}

# The constraints for every instance of one entity, behind all others
proc read_entity_constraints {sources} {
    foreach source [lsearch -all -inline $sources *.xdc] {
        read_xdc -ref [file rootname [file tail $source]] $source
        # They ask for the periods of the clocks
        set_property PROCESSING_ORDER LATE [get_files $source]
    }
}

# Moves cells of the paths that are still too long, and routes them again
proc phys_opt_after_route {} {
    phys_opt_design
}

# The mean time until one of the synchronizers fails, see sync_bits_1_0.md. For that Vivado has to know how often the bits
# change, and it leaves out those that it takes for constant. So each gets the most that a bit of a number in gray code can
# have, a change in every second clock.
#
# It takes the time to settle from the slack. The limits in sync_bits_1_0.xdc for the ways between the registers make that smaller,
# but a register still has the whole clock. So this gives the ways a whole clock again, behind all other reports.
proc report_synchronizers {} {
    foreach settled [get_cells -quiet -hierarchical -filter {NAME =~ */settled_reg[*]}] {
        set meta   [get_cells [string map {settled_reg meta_reg} $settled]]
        set stable [get_cells [string map {settled_reg stable_reg} $settled]]
        set period [get_property -min PERIOD [get_clocks -of_objects [get_pins $settled/C]]]
        set_max_delay -reset_path -from $meta -to $settled $period
        set_max_delay -reset_path -from $settled -to $stable $period
    }
    foreach cell [get_cells -quiet -hierarchical -filter {NAME =~ */source_reg[*]}] {
        set period [get_property -min PERIOD [get_clocks -of_objects [get_pins $cell/C]]]
        set_switching_activity -static_probability 0.5 -signal_rate [expr {500.0 / $period}] [get_nets -of_objects [get_pins $cell/Q]]
    }
    report_synchronizer_mtbf -file synchronizer_mtbf.rpt
    reset_switching_activity -all  ;# the estimate of the power has nothing to do with this
}

# Everything behind the synthesis, with the reports that build_ooc.py judges
proc implement {} {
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
    report_synchronizers
}
