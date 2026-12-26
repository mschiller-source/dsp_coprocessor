<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# axi_to_axil

Connects a processor with an AXI4 port to registers with AXI4-Lite. The ports of the Zynq UltraScale+ to the fabric are AXI4 with up to 128 bits, and
the registers of this project have 32.

## Block diagram

```mermaid
flowchart LR
  axi(["s_axi<br/>AXI4, bursts"]) -- "address, data" --> w["Writes<br/>one word after the other"]
  axi -- "address" --> r["Reads<br/>one word after the other"]
  w --> axil(["o_axil, i_axil<br/>AXI4-Lite, 32 bits"])
  r --> axil
  axil -- "all words are written" --> w -- "one answer" --> axi
  axil -- "words" --> r -- "beats" --> axi
```

## How it works

- **A burst becomes single accesses of 32 bits,** in the order of the AXI standard: beat after beat, and the lowest address of a beat first. All
  kinds of bursts work (INCR, WRAP, FIXED), of any length, with beats of any size, and from any address. So software may use accesses of 64 or 128 bits.
- **Only what was asked for:** a write makes no access to a register of which no byte has a strobe, and a read none to a register that is not in its beats. Both could
  have an effect on the hardware.
- **The answer to a write comes when all registers have their values.**
- One write and one read at a time. They do not wait for each other.
- **Time:** with a slave that answers at once, a write of one register takes 10 clocks and a read 8. It is meant for registers, not for much data.

## Errors

On the Zynq UltraScale+, an error in the answer to a write stops Linux completely. A program that writes to a wrong address would do that. After an
error in the answer to a read, only the program ends. So by default all answers are OKAY:

| Access that failed | `g_report_errors => false` | `g_report_errors => true` |
| --- | --- | --- |
| Write | OKAY, and nothing happens | DECERR |
| Read | OKAY, all bits of the word are 1 | DECERR, all bits of the word are 1 |

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_data_width` | `positive range 32 to 128` | `128` | Width of the AXI4 data: 32, 64 or 128 |
| `g_id_width` | `positive` | `16` | Width of the IDs. An answer has the ID of its burst |
| `g_report_errors` | `boolean` | `false` | Report failed accesses, see above |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high. A burst that is under way gets no answer |
| `s_axi_aw*` | bus | | Write address. Of the address only the lowest 16 bits |
| `s_axi_w*` | bus | | Write data. `s_axi_wlast` is not used, the length says it |
| `s_axi_b*` | bus | | Write response |
| `s_axi_ar*` | bus | | Read address |
| `s_axi_r*` | bus | | Read data. What was not asked for in a beat can be anything |
| `o_axil` | out | `t_axil_to_slave` | To the registers, see `pkg_axil` |
| `i_axil` | in | `t_axil_from_slave` | From the registers |

## Known issues

- **A slave that never answers holds up the processor for ever.** There is no time limit. All slaves of this project answer every access.
- Exclusive accesses get the answer OKAY, which says that they were not exclusive. `AWCACHE`, `AWPROT`, `AWQOS` and their like are not connected.
- The registers repeat every 64 KB in the address space of the port.

## Test

`python run.py "*axi_to_axil*"`: random bursts of every kind, size and length, with strobes that have gaps, reads and writes at the same time, with and without
pauses on all channels, for 32, 64 and 128 bits. The registers note each access, and the test compares this list with the one of the AXI standard. More tests are for errors, and
for resets at any time.
