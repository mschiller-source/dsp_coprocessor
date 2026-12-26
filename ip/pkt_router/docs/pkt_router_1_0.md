<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_router

Sends each packet from software through the blocks that its header lists. Packets that have no block in common run at the
same time. The [requirements](../../../docs/requirements.md#6-routes) say what a route can be.

## Block diagram

```mermaid
flowchart LR
  packets(["i_packets<br/>from the DMA"]) --> ingress["Header readers<br/>pkt_router_ingress<br/>one for each stream"]
  ingress --> xbar["Crossbar<br/>axis_crossbar"]
  xbar --> to(["o_to_blocks"])
  to -.-> blocks[["Blocks<br/>not part of the router"]]
  blocks -.-> from(["i_from_blocks"])
  from --> xbar
  ingress -- "hops, tag" --> control["Route controller<br/>pkt_router_control"]
  control -- "start, reject" --> ingress
  control -- "connect" --> xbar
  xbar -- "busy" --> control
```

| Part | What it does |
| --- | --- |
| `pkt_router_ingress` | Holds a packet at its list of hops until the controller starts it. Throws bad packets away up to their `tlast` |
| `pkt_router_control` | Looks at the waiting packets in turn, checks each route, and connects all of it when all of its blocks are free |
| `axis_crossbar` | Connects any input to any output, all at full rate at the same time. A connection ends by itself after `tlast`. Has a register at each input, and a register and a FIFO of 16 words at each output |
| `pkg_pkt_router` | The table of blocks and their ports, and the reasons for a drop |

## How a packet starts

- **All or nothing.** A packet gets all blocks of its route at once, so two packets can never each hold a block that the
  other one needs.
- **Block numbers** are positions in the table `g_blocks`.
- **Bad packets** are dropped before they reach a block. `o_drop` tells the DMA, whose registers count them and keep the reason.
- **No starvation:** the first packet that has to wait for a block claims all blocks it needs. Nothing else can
  start on those until it did.
- **Two packets can meet in one block**, one at each input. They need the same tag and the same list of hops, must come on
  two different streams, and start together.

| Reason | Meaning |
| --- | --- |
| 1 | Not a header this version understands |
| 2 | The packet ended inside its header |
| 3 | There is no block with this number |
| 4 | The route is not possible |
| 5 | Software stopped the channel while the packet waited |

## Timing

![Timing of two packets](pkt_router_timing.svg)

Both packets go to block 0, a DMA channel to software.

- **Start:** the first header is complete in clock 10 and leaves from clock 29 on: 19 clocks for a route of one block. A longer
  route takes longer, because the controller looks at one hop after the other.
- **Between two packets:** the last word of the first packet leaves in clock 40, the second header from clock 53 on. The block
  is idle for 12 clocks.
- **After the start** a word passes the router in four clocks: B goes in during clock 35 and comes out in clock 39. Two registers, one at
  the input and one behind the multiplexer of the output, leave time for long wires. Two more clocks are the FIFO. It has room for all words that
  are on their way when the block stalls, so the ready signals have registers too.
- **A bad header** is dropped 5 clocks after its first word. If the packet ends before that, the next one waits for as long.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_num_packets` | `positive` |  | Number of streams from software |
| `g_blocks` | `t_block_ports_array` |  | For each block number the router ports of its inputs and outputs. -1 for one that it does not have |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high |
| `i_packets` | in | `t_stream_array(0 to g_num_packets-1)` | Packets from software |
| `o_packets_ready` | out | `std_logic_vector(0 to g_num_packets-1)` | Their ready |
| `o_to_blocks` | out | `t_stream_array(0 to f_num_to_blocks(g_blocks)-1)` | To the inputs of the blocks |
| `i_to_blocks_ready` | in | `std_logic_vector(0 to f_num_to_blocks(g_blocks)-1)` | Their ready |
| `i_from_blocks` | in | `t_stream_array(0 to f_num_from_blocks(g_blocks)-1)` | From the outputs of the blocks |
| `o_from_blocks_ready` | out | `std_logic_vector(0 to f_num_from_blocks(g_blocks)-1)` | Their ready |
| `i_cancel` | in | `std_logic_vector(0 to g_num_packets-1)` | Drop the packet that waits on this stream. It has no effect on one that has started |
| `o_waiting` | out | `std_logic_vector(0 to g_num_packets-1)` | A packet waits on this stream, for its blocks or for its partner |
| `o_drop` | out | `std_logic_vector(0 to g_num_packets-1)` | A packet was dropped. One clock for each |
| `o_drop_reason` | out | `t_drop_reason_array(0 to g_num_packets-1)` | Why, see above |

A block must take each packet up to its `tlast`, and end each packet it sends with one `tlast`.

## Streams that part and meet again

Example: one output of the NCO goes straight to the multiplier, the other one through an FFT first. The multiplier waits for the FFT.
Meanwhile the direct path fills up and stops the NCO, so the FFT never gets the rest of its frame. Stopping the DMA channel does
not help, as its packet cannot move on.

`PacketHeader.to_words()` in `packet_1_0.py` raises a `ValueError` for such a route. The rule:

- **Blocks without a wait are always fine:** NCO, coefficient memory and multiplier, in any number on either way.
- **Up to 32 samples of difference are fine.** This is how much later one of the streams comes than the other, so one FFT with up to 32
  points can be on one of the ways. The FIFOs hold about 50 samples behind the second output of the NCO, which is the smallest
  number, and more if the samples come without a gap. So 64 points get through at full speed, but hang if the memory is slow.
- **FFTs of the same size and overlap on both ways are fine.**
- **The FIR, the resampler and the CFAR detector cannot be on only one of the ways.** They change the number of samples, so the streams
  no longer belong together. The multiplier hangs, or cuts the longer one and sets the error flag. An FFT that gives more or fewer
  results than it gets samples counts as such a block, unless the inverse one behind it makes up for that.
- **Two packets that meet in two blocks** follow the same rule. One of them can wait for the other in one block, and the other way
  round in the second one.

In front of the place where the streams part and behind the one where they meet everything is allowed. The rule is on the safe side: it
also refuses a few routes that would just fit, such as FFTs of 64 and 128 points on the two ways.

The numbers it needs are in `needs` and `ratio` of each `Hop`. The functions in `blocks_1_0.py` fill them in. A `Hop` that is made
without them, or that was read from a header, counts as a block without a wait. A new block that waits has to fill them in too.

## Known issues

- **Two outputs that meet again behind different delays can hang.** The router lets such a route through, and only a
  [reset](../../axi_sgdma/docs/axi_sgdma_1_0.md#reset-by-software) helps then, which software can give. The Python driver refuses it, see [above](#streams-that-part-and-meet-again). Other software has to do the same.
- **Packets that meet must have the same order on all streams.** With several such pairs in different orders each one
  waits for the partner of the other, until software stops one of the channels.
- A route cannot use a block twice. Such a packet is dropped with reason 4.
- A packet that ends inside its settings has started already. It goes on, with the error flag.

## Size

5,129 LUTs and 4,190 registers for 2 streams from software and the 10 blocks of the routed `dsp_coproc`.

## Test

- `python run.py "*pkt_router*"`: random routes against a Python model, bad routes, stalls, cancelling and fairness.
- `python run.py "*axis_crossbar*"`: the crossbar alone. Every input has its next packet ready right behind `tlast`, and new connections come as early as they may,
  which the router never does. With stalls on both sides, dropped packets and resets, and all outputs at full rate at the same time.
