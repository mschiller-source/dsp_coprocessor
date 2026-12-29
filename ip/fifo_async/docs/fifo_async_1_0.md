<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# fifo_async

A small FIFO between two clocks of any ratio and phase, in distributed RAM. The oldest word is on `o_data` whenever `o_valid` is
high, and is taken when `i_ready` is high too, so both sides work like an AXI stream. For a FIFO with one clock use
[fifo_sync](../../fifo_sync/docs/fifo_sync_1_0.md).

## Block diagram

```mermaid
flowchart LR
  subgraph write["i_clk_in"]
    in(["i_data, i_valid"]) --> ram["RAM<br/>2**g_depth_log2 words"]
    wr["Written<br/>words"] --> ram
    room["Compare"] --> ready(["o_ready, o_count"])
    wr --> room
  end
  subgraph read["i_clk_out"]
    reg["Output register"] --> out(["o_data, o_valid"])
    rd["Fetched words"]
    have["Compare"]
    rd --> have
  end
  ram --> reg
  rd --> ram
  wr -- "gray code<br/>sync_bits" --> have
  out -- "taken words, gray code<br/>sync_bits" --> room
```

Each side counts its words. The counts go to the other side in gray code, where only one bit changes at a time, through
[sync_bits](../../sync_bits/docs/sync_bits_1_0.md).

## Flags and timing

![Timing with the same clock on both sides](fifo_async_timing.svg)

- **Input to output takes 1 clock of `i_clk_in` and 4 to 6 of `i_clk_out`,** counted from the edge that takes the word. With the same clock on both
  sides, as here, a word that goes in at the end of clock 1 is on the output in clock 8.
- **It holds 2\*\*g_depth_log2 words**, the one in the output register included.
- **`o_count` is never too low.** It hears that a word was taken 1 clock of `i_clk_out` and 3 to 5 of `i_clk_in` later. So `o_ready` can stay
  low for that long when there is room again. `o_count` = 0 means that nothing is on its way any more, not even in the output register.
- **Full rate** needs 16 words, `g_depth_log2` = 4. Then one word passes in each clock of the slower side, without gaps. With fewer words
  it is slower, and works as well.

## Reset

**Both sides have to be in reset at the same time**, for at least 6 clocks of the slower side. After that they can come out of it
in any order and at any time. If only one of them is reset, its count starts again from 0 while that of the other one goes on, and old words
come out again or new ones are lost. [sync_reset](../../sync_bits/docs/sync_bits_1_0.md#resets) makes such resets. It counts no clocks for this, but waits for an
answer that takes the same way as the pointers of a FIFO.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_width` | `positive` | `64` | Bits in a word |
| `g_depth_log2` | `positive range 1 to 6` | `4` | It holds 2\*\*g_depth_log2 words |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk_in` | in | `std_logic` | Clock of the input |
| `i_reset_in` | in | `std_logic` | Synchronous reset, active high. See above |
| `i_data` | in | `std_logic_vector(g_width-1 downto 0)` | Word to write |
| `i_valid` | in | `std_logic` | There is a word on `i_data` |
| `o_ready` | out | `std_logic` | The FIFO takes the word. Low when it is full |
| `o_count` | out | `unsigned(g_depth_log2 downto 0)` | Words that the output side has not taken yet, some clocks late |
| `i_clk_out` | in | `std_logic` | Clock of the output |
| `i_reset_out` | in | `std_logic` | Synchronous reset, active high. See above |
| `o_data` | out | `std_logic_vector(g_width-1 downto 0)` | The oldest word |
| `o_valid` | out | `std_logic` | There is a word on `o_data`. Low when the FIFO is empty |
| `i_ready` | in | `std_logic` | The word on `o_data` is taken |

## Constraints

Vivado needs `fifo_async_1_0.xdc` and `sync_bits_1_0.xdc`, which are next to the VHDL files, for every instance:
`read_xdc -ref`, as in `vivado/build_ooc.tcl`. They limit the delay of the counts and of the RAM (`set_max_delay -datapath_only`), and how far
the bits of a count can be apart (`set_bus_skew`). They ask Vivado for the periods, so there is nothing to change when the clocks do. If one of
the pins has several clocks, because there is a BUFGMUX before it, the shortest period counts.

## Known issues

- A reset does not clear `o_data`. Look at it only while `o_valid` is high.
- A clock that stops also stops the other side: it does not get room, or words, any more. Nothing is lost.
- It is meant for a few words. The RAM is always distributed RAM.

## Size

Routed: 112 LUTs and at most 216 registers for 32 words of 131 bits, at most 45 LUTs and 89 registers for 64 words of 3 bits.

## Test

`python run.py "*fifo_async*"` compares it with a Python queue, with 2 to 32 words and random clocks from 1:3 to 3:1, under random traffic, at full rate and
with resets in the middle. In the simulation a bit that changes close to an edge of the other clock arrives in time or one clock later, at random.
