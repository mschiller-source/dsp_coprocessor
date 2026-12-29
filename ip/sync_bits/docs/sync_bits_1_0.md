<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# sync_bits

Takes bits from one clock to another one, of any ratio and phase. Everything that crosses between two clocks in this design goes through it, through the
RAM of a [fifo_async](../../fifo_async/docs/fifo_async_1_0.md) or through a [sync_handshake](../../sync_handshake/docs/sync_handshake_1_0.md).
`sync_reset` in the same directory makes the resets of two clocks that exchange data.

## Block diagram

```mermaid
flowchart LR
  in(["i_bits"]) --> source["Register<br/>i_clk_in"]
  source --> meta["Register<br/>i_clk_out"]
  meta --> settled["Register<br/>i_clk_out"]
  settled --> stable["Register<br/>i_clk_out"]
  stable --> out(["o_bits"])
```

The second register can hang between 0 and 1 for a moment when its input changes at the edge of the clock. The two behind it give it time to settle.
With one of them there was too little at 450 MHz: Vivado calculated that one of all 105 bits in the design for the board would go wrong every 12 years, and
in other builds of the same VHDL every 1,400 or 2,700. With both it was 10<sup>14</sup> years or more, until one build came to only 2 &middot; 10<sup>10</sup>: the
registers are next to each other, but the router makes detours between them that just fit into a clock, and that time is missing. So the constraints now limit
each of the two ways to a third of a clock, and the same design came to 10<sup>18</sup> years. `scripts/build_ooc.py` checks this in each build, and wants
10<sup>6</sup>: then the chance of a failure within 30 days is 1 in 12 million. Vivado calculates it from the slack, so `vivado/steps.tcl` lifts the two limits before that report.

## What it can be used for

The bits do not arrive together: of two that change in the same clock one can be a clock later than the other. So use it for

- **bits that have nothing to do with each other,**
- **a number in gray code** that goes up or down by 1. Then only one bit is on its way.

A bit has to stay for more than one clock of `i_clk_out`, or it gets lost. Where that is not certain the sender waits for an answer, which comes back the
same way.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_width` | `positive` | `1` | Number of bits |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk_in` | in | `std_logic` | Clock that the bits come from |
| `i_bits` | in | `std_logic_vector(g_width-1 downto 0)` | The bits |
| `i_clk_out` | in | `std_logic` | Clock that the bits go to |
| `o_bits` | out | `std_logic_vector(g_width-1 downto 0)` | The bits, 1 clock of `i_clk_in` and 2 to 4 of `i_clk_out` later |

## Resets

`sync_reset_1_0` connects the resets of two clocks, a and b, that exchange data. FIFOs and handshakes between them count on both sides, so one side alone
must never start again from 0.

- **A reset on either side, `i_reset_a` or `i_reset_b`, resets both,** also when it lasts only one clock. Its own side is in reset one clock later, the other one
  some clocks after that.
- **Both stay in reset together** until each one knows that all registers of the other one have their starting values.
- **b comes out first, then a.** a gets the side that software talks to. While it is in reset it takes no accesses, so software has to wait until
  both sides are ready. A reset of b alone takes some clocks to get to a. An access in this time can stay without an answer.
- **Both clocks have to run.** Until they do, both sides stay in reset. This is also the state after the FPGA is configured.

## Constraints

Vivado needs `sync_bits_1_0.xdc`, which is next to the VHDL file, for every instance: `read_xdc -ref`, as in `vivado/build_ooc.tcl`. All bits have to
arrive within one period of the faster clock. The registers have the attribute `ASYNC_REG`, so they are placed next to each other, and the ways between them
may take a third of a period of `i_clk_out`. If one of the pins has several clocks, because there is a BUFGMUX before it, the shortest period counts.

## Known issues

- Vivado's `report_cdc` gives a warning for each group of bits (CDC-6). It cannot know that they do not belong together, or are in gray code. No path
  is unsafe or without a synchronizer.
- For parts of the 7 series Vivado cannot calculate the mean time until a failure (`report_synchronizer_mtbf`). The constraints work there too.

## Test

`python run.py "*sync_reset*"` for the resets. The registers are tested with [fifo_async](../../fifo_async/docs/fifo_async_1_0.md#test) and with the whole DMA. In the simulation a bit that
changes close to an edge of `i_clk_out` arrives in time or one clock later, at random, as it would in hardware.
