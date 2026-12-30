<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# fpga_version_registers

For the FPGA of a radio: tells software which bitstream is in the FPGA. It says the same as [axil_fpga_version](../../axil_fpga_version/docs/axil_fpga_version_1_0.md),
but on the bus that the FPGA images of USRPs have for additions, and with a clock that can stop and have short pulses.

## Block diagram

```mermaid
flowchart LR
  script["vivado/fpga_version.tcl"] -- "version.mem" --> ram
  subgraph block["fpga_version_registers"]
    number["Number of<br/>the word"] --> ram["fpga_version_memory<br/>512 words"]
    steps["Steps after<br/>a write"] -- "enable, one clock" --> ram
    ram --> read["Registers"]
    steps -- "it is there" --> read
  end
  bus(["i_write"]) --> number
  bus --> steps
  read --> out(["o_read_data"])
```

## Registers

32 bits to write and 64 to read. With UHD: `poke32(address * 4, value)` and `peek64(address * 8)`.

| Address | Write | Read |
| --- | --- | --- |
| `g_base` | Bits 8 to 0: number of the word that is wanted. The others do not count | "FPGV", major version 1, minor version 0 |
| `g_base` + 1 | | Bit 63: the word is there. Bits 40 to 32: its number. Bits 31 to 0: the word, 0 until it is there |

**The words** are those of `axil_fpga_version`: word `n` is what has the address `4 * n` there. Words 0 to 4 are its
[registers](../../axil_fpga_version/docs/axil_fpga_version_regs_1_0.md), and the text begins with word 256.
[fpga_version_1_0.py](../../../dsp_coproc_python/fpga_version_1_0.py) decodes them.

**To read a word:** write its number, and read `g_base` + 1 until bit 63 is set and the number is the right one. Nobody else may write a number in between.

## How it works

- **The word is there for a read whose address comes 4 clocks after the write or later.** Software on the other side of a USB cable never sees bit 63 low after a write.
- **A write while another word is on its way** begins from the start. Only the last one counts, and the number always belongs to the word next to it.
- **The RAM is enabled for one clock after a write, and never else.** A pulse of the clock that is too short can change what is in an enabled block RAM, also without a
  write ([UG473](https://docs.amd.com/v/u/en-US/ug473_7Series_Memory_Resources)). The clock of a radio has such pulses when its rate changes, and software asks for
  nothing just then. The number does not change in the clock before that one, so also a clock that is a bit too short does no harm.
- **There is no reset.** Nothing can hang: whatever has happened, the next write begins from the start. If the clock stops, all stays as it is, and goes on when it
  comes back.
- **No value is a constant in the logic,** so the logic does not depend on the commit.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_base` | `natural` | `128` | The first of the 2 addresses |
| `g_file` | `string` | `""` | The file with the contents, see [axil_fpga_version](../../axil_fpga_version/docs/axil_fpga_version_1_0.md#generics). Without one all words are 0 |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock of the radio. It can stop |
| `i_write` | in | `std_logic` | A write to a register |
| `i_write_address` | in | `std_logic_vector(7 downto 0)` | Its address |
| `i_write_data` | in | `std_logic_vector(31 downto 0)` | And the value |
| `i_read_address` | in | `std_logic_vector(7 downto 0)` | Address to read |
| `o_read_data` | out | `std_logic_vector(63 downto 0)` | Its value, a clock later. 0 for the addresses of others |

## Known issues

- **Do not change the rate of the radio right after a write to `g_base`.** Read the word first: then the RAM is off again. If the clock gets a short pulse in the one
  clock in which it is on, words can be wrong until the FPGA is loaded again.
- Those of [axil_fpga_version](../../axil_fpga_version/docs/axil_fpga_version_1_0.md#known-issues) about the contents.

## Size

Alone in an XC7K325T-2, placed and routed with Vivado 2026.1: 56 registers, 30 LUTs and one RAMB18E1, half a block RAM. With 61.44 MHz the setup slack is 14.7 of
16.3 ns, without the ways to the ports. `ENARDEN` and `ENBWREN` of the RAM come straight from the register `enable`. With other contents the placed and routed netlist is
the same but for the `INIT` of the RAM.

## Test

`python run.py "*fpga_version_registers*"` compares each clock with a model, both what is read and the enable of the RAM: every word of a file with random contents, and
without a file, up, down and in any order, with pauses and without. A write in each step of the one before it. Writes and reads for others. A clock that stops at any
time.
