<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# fifo_sync

A FIFO with one clock. The oldest word is on `o_data` whenever `o_valid` is high, and is taken when `i_ready` is
high too, so both sides work like an AXI stream.

## Block diagram

```mermaid
flowchart LR
  in(["i_data, i_valid"]) --> ram["RAM<br/>2**g_depth_log2 words"]
  ram --> reg["Output register<br/>1 word"]
  reg --> out(["o_data, o_valid"])
  wr["Write pointer"] --> ram
  rd["Read pointer"] --> ram
  cnt["Counters"] --> wr
  cnt --> rd
  cnt --> ready(["o_ready"])
  cnt --> count(["o_count"])
```

With `g_slow_ram` there is more behind the RAM. This is for a large UltraRAM and a fast clock: such a RAM needs
most of a clock to give a word, which leaves no time for logic behind it.

```mermaid
flowchart LR
  in(["i_data, i_valid"]) --> ram["RAM<br/>2**g_depth_log2 words"]
  ram --> regs["Two registers"]
  regs --> small["Small RAM<br/>16 words"]
  small --> reg["Output register<br/>1 word"]
  reg --> out(["o_data, o_valid"])
```

A word leaves the large RAM as soon as it has a place in the small one, so `i_ready` does not reach the large RAM.

## Flags and timing

| What | How to see it |
| --- | --- |
| Full | `o_ready` is low |
| Empty | `o_valid` is low |
| Almost full or almost empty | Compare `o_count` with a limit |

![Timing of the flags](fifo_sync_timing.svg)

A word moves at the rising edge that ends a clock in which valid and ready are both high.

- **Input to output takes two clocks.** D0 goes in during clock 1 and is on the output in clock 3.
- **`o_count` is ahead of `o_valid`.** In clock 2 it is 1 already, while the word is still on its way to the output
  register. Use `o_valid`, not `o_count`, to tell if there is a word to take.
- **It holds 2\*\*g_depth_log2 + 1 words**, because of the output register: 5 here. `o_ready` falls in the clock
  after the last one of them went in.
- **`o_ready` rises one clock after the first read.** The full FIFO is read in clock 9 and takes D5 in clock 10.
- **Full rate** needs at least two words inside. Then a word goes in and one comes out in each clock.

With `g_slow_ram` it takes six clocks from input to output, it holds 2\*\*g_depth_log2 + 17 words, and full rate needs
at least six words inside.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_width` | `positive` | `64` | Bits in a word |
| `g_depth_log2` | `positive` | `5` | The RAM has 2\*\*g_depth_log2 words |
| `g_ram_style` | `string` | `"auto"` | Kind of RAM: auto, distributed, block or ultra |
| `g_slow_ram` | `boolean` | `false` | More registers behind the RAM, for UltraRAM with a fast clock. Needs `g_depth_log2` of 5 or more |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high. Empties the FIFO |
| `i_data` | in | `std_logic_vector(g_width-1 downto 0)` | Word to write |
| `i_valid` | in | `std_logic` | There is a word on `i_data` |
| `o_ready` | out | `std_logic` | The FIFO takes the word. Low when it is full |
| `o_data` | out | `std_logic_vector(g_width-1 downto 0)` | The oldest word |
| `o_valid` | out | `std_logic` | There is a word on `o_data`. Low when the FIFO is empty |
| `i_ready` | in | `std_logic` | The word on `o_data` is taken |
| `o_count` | out | `unsigned(g_depth_log2 downto 0)` | Number of words inside, with the one in the output register |

## Known issues

- Without `g_slow_ram` an UltraRAM has no output register. It is slow then, and the chip allows only 404 MHz.
- A reset does not clear the RAM or `o_data`. Look at `o_data` only while `o_valid` is high.
- It cannot connect two clocks.

## Test

`python run.py "*fifo_sync*"` compares it with a Python queue in every clock, with 2 and 32 words, and with `g_slow_ram`.
