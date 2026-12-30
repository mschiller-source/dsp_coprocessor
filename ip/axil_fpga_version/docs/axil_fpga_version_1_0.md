<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# axil_fpga_version

Tells software which bitstream is in the FPGA: from which commit it was made, when and how. A script writes that when the bitstream is made, so nobody has to
remember to do it.

## Block diagram

```mermaid
flowchart LR
  git(["git"]) --> script["vivado/fpga_version.tcl"]
  ci(["variables<br/>of GitLab"]) --> script
  script -- "version.mem" --> ram
  subgraph block["axil_fpga_version"]
    ram["fpga_version_memory<br/>512 words"] --> control["state machine"]
  end
  control --> master(["i_axil, o_axil"])
```

## How it works

- **The script** `write_fpga_version` in [fpga_version.tcl](../../../vivado/fpga_version.tcl) writes a file with 512 lines, each a word of 32 bits as 8 hex
  digits. It needs git, and nothing of Vivado. [build_board.tcl](../../../vivado/build_board.tcl) shows how to use it:

  ```tcl
  source fpga_version.tcl
  write_fpga_version version.mem $folder_of_the_repository {{Vivado 2026.1} {any other line of text}}
  synth_design ... -generic g_version_file=[file normalize version.mem]
  ```

- **All of it is the contents of one block RAM,** in `fpga_version_memory_1_0`. No value is a constant in the logic, so the logic does not depend on the commit. Otherwise
  each commit would be placed and routed in another way, and the timing could fail because of the date.
- **Software** reads it with [fpga_version_1_0.py](../../../dsp_coproc_python/fpga_version_1_0.py), from the FPGA or from the file.
- A write does nothing. It is answered without an error.
- For the FPGA of a radio [fpga_version_registers](../../fpga_version_registers/docs/fpga_version_registers_1_0.md) has the same RAM on another bus.
- **Time:** a read takes 4 clocks. Reads and writes do not wait for each other.

## What it says

The [registers](axil_fpga_version_regs_1_0.md) have the date, the commit and the version number for programs. The text behind them is for people:

```
v1.2.3-4-g89abcdef
commit 89abcdef0123456789abcdef0123456789abcdef
made 2026-12-31 23:59:58 UTC by GitLab, job 1234
kr260_1_0 for xck26-sfvc784-2LV-c
Vivado 2026.1
```

- The first line is what `git describe` says: the last tag that starts with `v` and a digit, how many commits came after it, and the commit. Without such a tag it is only the commit.
- **`-dirty` at the end of the first line**, and bit 28 of `time`, say that some files were not as in the commit. Files that git ignores do not count.
- The version number is that of the last tag with a name such as `v1.2.3`, each number up to 255. Other tags do not count for it. Without such a tag it is 0.0.0.
- In the pipeline of a tag that starts with `v` and a digit, the name in the first line is that tag, also when the commit has several.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_file` | `string` | `""` | The file with the contents. Without one all words are 0. Use an absolute path: each tool looks for others in another folder |

## Inputs and outputs

The records of `pkg_axil` have all signals of one direction.

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high. It ends an access without an answer |
| `i_axil` | in | `t_axil_to_slave` | From the master. Only bits 10 to 2 of an address count |
| `o_axil` | out | `t_axil_from_slave` | To the master |

## Known issues

- The contents get into the design in synthesis. A bitstream from an old checkpoint says what was true for the checkpoint.
- It says that files were changed, but not how. Only a bitstream from a clean checkout can be made again.
- A shallow clone (`git clone --depth`) does not have the older tags, so the version number can be 0.0.0 there. The commit is right all the same.
  `git fetch --unshallow --tags` gets the tags.
- In a window of 4 KB everything is there twice.
- A text of more than 1023 characters is cut off.

## Size

15 registers, 3 LUTs and half a block RAM.

## Test

- `python run.py "*axil_fpga_version*"`: every word of a file with random contents, and without a file, in random order with pauses, while writes go on that must not
  change anything, and with resets in the middle of an access.
- `python -m unittest dsp_coproc_python.test_fpga_version_1_0`: the script, in git repositories with and without tags, changes and GitLab.

The layout of the registers, and the idea to fill a memory from a Tcl script, come from the block `aximm_fpga_version` of SiriusHDL. So the same software can read both.
The code is new.
