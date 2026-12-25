<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# axil_async

Connects an AXI4-Lite master to a slave that has another clock, of any ratio and phase. It is meant for registers.

## Block diagram

```mermaid
flowchart LR
  master(["i_master, o_master<br/>i_clk_master"]) -- "address and data" --> w["FIFO<br/>writes"]
  master -- "address" --> r["FIFO<br/>reads"]
  w --> slave(["o_slave, i_slave<br/>i_clk_slave"])
  r --> slave
  slave --> b["FIFO<br/>write responses"] --> master
  slave --> d["FIFO<br/>data that was read"] --> master
```

Each FIFO is a [fifo_async](../../fifo_async/docs/fifo_async_1_0.md) for two words.

## How it works

- **The responses are those of the slave.** So a master that has the response to a write knows that the slave has the value, as without a crossing.
- Address and data of a write go into the FIFO together, when both are there.
- Reads and writes do not wait for each other.
- **Time:** an access takes some 5 clocks of each side more than without the crossing.

## Inputs and outputs

The records of `pkg_axil` have all signals of one direction.

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk_master` | in | `std_logic` | Clock of the master |
| `i_reset_master` | in | `std_logic` | Synchronous reset, active high. See the known issues |
| `i_master` | in | `t_axil_to_slave` | From the master |
| `o_master` | out | `t_axil_from_slave` | To the master |
| `i_clk_slave` | in | `std_logic` | Clock of the slave |
| `i_reset_slave` | in | `std_logic` | Synchronous reset, active high |
| `o_slave` | out | `t_axil_to_slave` | To the slave |
| `i_slave` | in | `t_axil_from_slave` | From the slave |

## Known issues

- **Both sides have to be in reset at the same time**, see [fifo_async](../../fifo_async/docs/fifo_async_1_0.md#reset).
- An access that is on its way when a reset comes gets no answer. A write can reach the slave once more just before its own reset. So software has to
  write everything behind the crossing again after a reset, also memories, which a reset does not clear.
- `AWPROT` and `ARPROT` do not reach the slave.

## Size

As part of the routed [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#size): 111 LUTs and 167 registers.

## Test

`python run.py "*axil_async*"`: random accesses with clocks from 1:3 to 3:1, many at the same time, with pauses on all channels, and with errors from the slave.
