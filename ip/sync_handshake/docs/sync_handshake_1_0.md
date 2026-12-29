<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# sync_handshake

Takes a word from one clock to another one, of any ratio and phase, and then the next one. It is for values that belong together and do not change
often: settings, counters, times. For a stream of words, or if some have to wait, use [fifo_async](../../fifo_async/docs/fifo_async_1_0.md). For single
bits [sync_bits](../../sync_bits/docs/sync_bits_1_0.md) is enough.

## Block diagram

```mermaid
flowchart LR
  subgraph input["i_clk_in"]
    in(["i_data, i_valid"]) --> held["Register<br/>stands still"]
    sent["Flag<br/>toggles"]
    compare["Compare"] --> ready(["o_ready"])
    sent --> compare
  end
  subgraph output["i_clk_out"]
    arrived["Register"] --> out(["o_data, o_valid"])
    received["Flag that<br/>has arrived"] -- "has changed" --> arrived
  end
  held -- "word" --> arrived
  sent -- "sync_bits" --> received
  received -- "sync_bits" --> compare
```

1. The input side takes a word into a register, and its flag toggles.
2. The flag goes through three registers of `i_clk_out`. The word has arrived long before that, so all its bits are taken at once.
3. The flag goes back. Only then `o_ready` is high again, and the register can change.

## Timing

![Two words with the same clock on both sides](sync_handshake_timing.svg)

- **Input to output takes 1 clock of `i_clk_in` and 3 to 5 of `i_clk_out`,** counted from the edge that takes the word. With the same clock on both sides,
  as here, a word that goes in at the end of clock 1 is on the output in clock 7.
- **From one word to the next it takes 5 to 7 clocks of `i_clk_in` and 4 to 6 of `i_clk_out`.** With 200 MHz and 61.44 MHz that is 0.09 to 0.14 &micro;s.
- **`o_valid` is high for one clock for each word. `o_data` stays as it is until the next one.** It changes in one clock, so it can also be used
  without `o_valid`.
- **When `o_ready` is high again, the word before has arrived.**

## Reset

- **A reset does not touch the flags.** If it set them to 0, the side that is reset later could see one toggle, and take the old word a second time. As they
  are, both sides always agree, whichever is reset, and when. No word comes out twice, and the block never gets stuck.
- **`o_ready` is low while either side is in reset,** and goes high when both are out of it. They can come out of it in any order. What is taken after that
  arrives. The input side hears of a reset of the other one up to 5 of its clocks late.
- **A word that is on its way when the output side is reset is dropped.** `o_data` keeps the value of the last word that has come out.
- **Both sides have to be in reset at the same time** for at least 6 clocks of the slower one, if nothing from before the reset may come out after
  it. [sync_reset](../../sync_bits/docs/sync_bits_1_0.md#resets) makes such resets. It counts no clocks for this, but waits for an answer, so it also works
  if a clock stops. If only the input side is reset, a word that is on its way still comes out, once.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_width` | `positive` | | Bits in a word |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk_in` | in | `std_logic` | Clock of the input |
| `i_reset_in` | in | `std_logic` | Synchronous reset, active high. See above |
| `i_data` | in | `std_logic_vector(g_width-1 downto 0)` | The word |
| `i_valid` | in | `std_logic` | There is a word on `i_data`. It is taken when `o_ready` is high too |
| `o_ready` | out | `std_logic` | The word before has arrived, and neither side is in reset |
| `i_clk_out` | in | `std_logic` | Clock of the output |
| `i_reset_out` | in | `std_logic` | Synchronous reset, active high. See above |
| `o_data` | out | `std_logic_vector(g_width-1 downto 0)` | The last word that has arrived. 0 before the first one |
| `o_valid` | out | `std_logic` | One clock for each word: there is a new one on `o_data` |

## Constraints

Vivado needs `sync_handshake_1_0.xdc` and `sync_bits_1_0.xdc`, which are next to the VHDL files, for every instance: `read_xdc -ref`, as in
`vivado/steps.tcl`. The word may take one period of `i_clk_out` (`set_max_delay -datapath_only`). It is read three of these clocks after it was
written at the earliest.

The files ask Vivado for the periods, so there is nothing to change when the clocks do. If one of the pins has several clocks, because there is a BUFGMUX
before it, the shortest period counts.

**No `set_false_path` or `set_clock_groups` between the two clocks:** Vivado ranks both above `set_max_delay`, so they would switch the limits off without a word.

## Known issues

- A clock that stops also stops the other side: `o_ready` stays low. Nothing is lost, and it goes on where it was.
- A reset does not clear `o_data`.
- Vivado's `report_cdc` gives a warning for each bit of the word (CDC-15), because it cannot know that the word stands still.

## Size

Routed: 4 LUTs and 144 registers for 64 bits, that is two registers for each bit and 16 more. With 450 MHz and 327 MHz on the KR260 the setup slack is 0.15 ns.

## Test

`python run.py "*sync_handshake*"` sends random words with clocks of any ratio from 1:50 to 50:1. It checks that each word comes out once, in order and
within the time above, and that the register stands still while the word crosses. In other runs one clock or both stop for some time, and there are resets of one side
or both, of any length and at any time, also from [sync_reset](../../sync_bits/docs/sync_bits_1_0.md#resets) with a handshake in each direction. In the simulation
a flag that changes close to an edge of the other clock arrives in time or one clock later, at random.
