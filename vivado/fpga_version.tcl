# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Says in a bitstream which commit it was made from, when and how. The blocks axil_fpga_version and fpga_version_registers show that
# to software.
#
#   source fpga_version.tcl
#   write_fpga_version version.mem [pwd] {{Vivado 2026.1} {for the KR260}}
#   synth_design ... -generic g_version_file=[file normalize version.mem]
#
# It needs nothing of Vivado, only git. The bits are those of ip/axil_fpga_version/cheby/axil_fpga_version_regs_1_0.cheby.

namespace eval fpga_version {
    variable words 512
    variable text_start 256
}

# What git says about the repository with this folder
proc fpga_version::git {folder args} {
    # Without the libraries of Vivado, which are not those that git was made for. And in a CI job the files belong to another
    # user: git does not work there without the option. Only for this folder, as the settings of a repository can name commands.
    if {[catch {exec env -u LD_LIBRARY_PATH git -c safe.directory=$folder -C $folder {*}$args 2>/dev/null} answer]} {
        error "this does not work in $folder: git $args"
    }
    return $answer
}

# A variable of GitLab, or ""
proc fpga_version::ci {name} {
    return [expr {[info exists ::env($name)] ? $::env($name) : ""}]
}

# Writes the contents for the RAM of these blocks: 512 lines, each a word of 32 bits as 8 hex digits.
#
# folder is the root of the git repository. notes are lines of text, for example about the tools. Returns the text for people.
proc write_fpga_version {file folder {notes {}}} {
    set now [clock seconds]
    set automatic [expr {[fpga_version::ci GITLAB_CI] eq "true"}]
    set changed 0
    set release {0 0 0}
    set lines {{from an unknown commit}}

    # Somebody can have the files without the repository, but not GitLab. One around them that does not know them is that of
    # something else.
    set folder [file normalize $folder]
    if {[catch {fpga_version::git $folder rev-parse HEAD} commit] || [fpga_version::git $folder ls-files .] eq ""} {
        if {$automatic} {error "git has no commit with the files in $folder"}
        set commit ""
    } else {
        set changed [expr {[fpga_version::git $folder status --porcelain --untracked-files=normal] ne ""}]
        # In the pipeline of a tag it is that one. Git would take the newest of several, and the old name of a renamed one.
        set name [fpga_version::ci CI_COMMIT_TAG]
        if {!$automatic || ![string match {v[0-9]*} $name]} {
            set name [fpga_version::git $folder describe --tags --always --abbrev=8 --match {v[0-9]*}]
        }
        set lines [list "$name[expr {$changed ? "-dirty" : ""}]" "commit $commit[expr {$changed ? ", with changes" : ""}]"]

        # The last tag such as v1.2.3. It fails if there is none.
        set tag $name
        if {![regexp {^v\d+\.\d+\.\d+$} $tag]} {
            catch {fpga_version::git $folder describe --tags --abbrev=0 --match {v[0-9]*.[0-9]*.[0-9]*} --exclude {*[!v0-9.]*} --exclude {*.*.*.*}} tag
        }
        if {[regexp {^v(\d+)\.(\d+)\.(\d+)$} $tag -> major minor patch]} {
            set release [lmap number [list $major $minor $patch] {scan $number %d}]
            foreach number $release {
                if {$number > 255} {error "the version numbers of $tag have to be below 256"}
            }
        }
    }

    set tagged [expr {$automatic && [fpga_version::ci CI_COMMIT_TAG] ne ""}]
    set branch [fpga_version::ci CI_COMMIT_BRANCH]
    set main [expr {$automatic && $branch ne "" && $branch eq [fpga_version::ci CI_DEFAULT_BRANCH]}]
    set other [expr {$automatic && $branch ne "" && !$main}]

    set by [expr {$automatic ? "by GitLab, job [fpga_version::ci CI_JOB_ID]" : "by hand"}]
    lappend lines "made [clock format $now -gmt true -format {%Y-%m-%d %H:%M:%S}] UTC $by" {*}$notes
    set text [join $lines \n]\n

    lassign [lmap field {Y m d H M S} {scan [clock format $now -gmt true -format %$field] %d}] year month day hour minute second
    set contents [lrepeat $fpga_version::words 0]
    lset contents 0 [expr {$year << 16 | $day << 8 | $month}]
    lset contents 1 [expr {$changed << 28 | $main << 27 | $other << 26 | $tagged << 25 | $automatic << 24 | $hour << 16 | $minute << 8 | $second}]
    lset contents 2 [expr {[lindex $release 0] << 16 | [lindex $release 1] << 8 | [lindex $release 2]}]
    if {$commit ne ""} {lset contents 4 [expr 0x[string range $commit 0 7]]}

    # As ASCII, with at least one zero behind it, and 4 characters in a word, the first one in the lowest bits
    set space [expr {4 * ($fpga_version::words - $fpga_version::text_start)}]
    set bytes [encoding convertto ascii [string range $text 0 $space-2]]
    binary scan [binary format a$space $bytes] iu* values
    set contents [lreplace $contents $fpga_version::text_start end {*}$values]

    set handle [open $file w]
    foreach word $contents {puts $handle [format %08X $word]}
    close $handle
    return $text
}
