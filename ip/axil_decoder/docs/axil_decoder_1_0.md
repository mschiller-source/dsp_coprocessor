<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# axil_decoder

Connects one AXI4-Lite master to several slaves, by address. The address space is divided into windows of equal size, and
each slave has one of them. It is meant for registers.

## Block diagram

```mermaid
flowchart LR
  master(["i_master, o_master"]) --> wr["Write<br/>one at a time"]
  master --> rd["Read<br/>one at a time"]
  wr --> find1{{"Which window?"}}
  rd --> find2{{"Which window?"}}
  find1 --> slaves(["o_slaves, i_slaves"])
  find2 --> slaves
  find1 -- "none" --> err["DECERR"]
  find2 -- "none" --> err
  err --> master
```

Reads and writes do not wait for each other.

## How it works

- The window is the address without its lowest `g_window_log2` bits. `g_windows` gives the window of each slave.
- The whole address goes to the slave. A slave uses only the lower bits.
- The write address and its data can come in any order.
- An access to a window that no slave has is answered with `DECERR`, and a read then gives 0. One slave can have `c_axil_others` in place of a
  number: it gets all these accesses. Behind it there can be another decoder.
- In reset it accepts no address and no data, so a master that starts too early waits.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_windows` | `integer_vector` |  | Number of the window of each slave, or `c_axil_others` |
| `g_window_log2` | `positive` | `6` | A window has 2\*\*g_window_log2 bytes |

## Inputs and outputs

The records of `pkg_axil` have all signals of one direction, for 16 bit addresses and 32 bit data.

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high |
| `i_master` | in | `t_axil_to_slave` | From the master: addresses, write data, and its valid and ready signals |
| `o_master` | out | `t_axil_from_slave` | To the master: read data, responses, and the other valid and ready signals |
| `o_slaves` | out | `t_axil_to_slave_array(0 to g_windows'length-1)` | To each slave |
| `i_slaves` | in | `t_axil_from_slave_array(0 to g_windows'length-1)` | From each slave |

## Known issues

- **There is no time limit.** A slave that never answers blocks all further accesses until a reset. The register blocks
  that we generate always answer.
- One write and one read at a time, so it is slow. This matters when many registers are written, as in
  loading [coefficients](../../pkt_coeff_memory/docs/pkt_coeff_memory_1_0.md).
- `AWPROT` and `ARPROT` do not reach the slaves.

## Size

As part of the routed [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#size):
60 LUTs and 111 registers with 3 slaves, one of them behind the crossing to the other clock.

## Test

`python run.py "*axil_decoder*"`: random reads and writes at the same time, in the windows of three slaves and next to them, with and without pauses on all
channels. With pauses, an end also waits now and then for valid before it gives ready. Each slave notes what it sees, and answers some accesses with an error. More tests are for a
slave that does not answer yet, for an address and its data that come far apart, for a master that is out of reset first, and for resets at any time. All of it once
with a slave for all other windows and once without.

The tests of [dsp_coproc_loopback](../../dsp_coproc_loopback/docs/dsp_coproc_loopback_1_0.md) and
[dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md) reach all registers through it.
