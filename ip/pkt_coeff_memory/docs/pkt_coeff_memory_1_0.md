<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_coeff_memory

Processing block that gives each sample a coefficient from memory. The first output is the input unchanged. The second one has
the coefficients, sample for sample. The memory holds several sets, and the header of each packet chooses one.

## Block diagram

```mermaid
flowchart LR
  axil(["i_axil"]) --> regs["Registers"]
  regs -- "coefficients" --> guard{{"Set in use?"}}
  guard -- "no" --> ram["UltraRAM<br/>g_num_sets sets"]
  guard -- "yes" --> refused["Refused,<br/>counted"]
  in(["i_in"]) --> shell["pkt_shell"]
  shell -- "sample valid" --> index["Index<br/>0 to block length - 1"]
  shell -- "set" --> ram
  index --> ram
  ram -- "18+18 bits" --> shell
  shell --> out1(["o_out_1<br/>the input"])
  shell --> out2(["o_out_2<br/>coefficients"])
```

## Settings

| Word | Bits | Field |
| --- | --- | --- |
| 0 | | [Gain word](../../pkt_shell/docs/pkt_shell_1_0.md#the-gain-word), for the coefficients |
| 1 | 15:0 | Set |
| 1 | 31:16 | The block does not use this. It is for software that works out the [time of the results](../../../docs/requirements.md#sample-rate-time-and-frequency-of-the-results): by how many samples the filter in this set is late. The driver of the correlator puts the length of its reference - 1 here |
| 1 | 47:32 | Block length, 1 to the size of a set |

The first sample of a packet gets coefficient 0. After a block length of samples it starts again at 0. With a gain of 1 the
18 bits of a coefficient are the top of the 32 bits on the output, where the multiplier takes them from without loss.

## Loading

Through the [registers](pkt_coeff_memory_regs_1_0.md), or `CoeffMemory.load` in `blocks_1_0.py`:

1. Write `address`: set \* size of a set + number of the coefficient.
2. For each coefficient write `data_i`, then `data_q`. The second one stores both and moves the address on.
3. Read `refused` to see if all of them were stored.

A write to the set that a packet is using is refused and counted. The address moves on all the same.

## Timing

Its outputs have the timing of [pkt_nco](../../pkt_nco/docs/pkt_nco_1_0.md#timing), but the second one is 4 clocks earlier: the
latency is 24 clocks, 17 of the shell and 7 of the memory.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_block_id` | `natural range 0 to 255` |  | Number of the block in the packet header |
| `g_num_sets` | `positive` | `4` | Number of sets |
| `g_set_size_log2` | `positive range 2 to 15` | `13` | A set has 2\*\*g_set_size_log2 coefficients |
| `g_ram_style` | `string` | `"ultra"` | Kind of RAM. An UltraRAM word holds two coefficients |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high, of the packets. Does not clear the coefficients |
| `i_reset_axil` | in | `std_logic` | The same for the registers. Only together with `i_reset`, which can also come alone |
| `i_axil` | in | `t_axil_to_slave` | Registers, AXI4-Lite: from the master |
| `o_axil` | out | `t_axil_from_slave` | Registers: to the master |
| `i_in` | in | `t_stream` | Input stream |
| `o_in_ready` | out | `std_logic` | Its ready |
| `o_out_1` | out | `t_stream` | The input, unchanged |
| `i_out_1_ready` | in | `std_logic` | Its ready |
| `o_out_2` | out | `t_stream` | The header, then a coefficient for each sample |
| `i_out_2_ready` | in | `std_logic` | Its ready |

## Known issues

- **Only the packet that is running protects its set.** Packets that still wait in the DMA do not. If software loads a set
  that a waiting packet will use, that packet gets the new coefficients. Load into a set that no packet in the queue uses.
- **Loading is slow:** two register writes for each coefficient, so 16,384 for a set of 8,192. There is no way to load a set by
  DMA.
- The coefficients cannot be read back.
- They are 0 after the FPGA is configured, and stay through a reset.

## Size

As part of the routed [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#size):
963 LUTs, 1,571 registers, 4 UltraRAMs and 2 DSPs, with 4 sets of 8,192.

## Test

`python run.py "*pkt_coeff_memory*"` compares it with the Python model, bit for bit, while other sets are loaded.
