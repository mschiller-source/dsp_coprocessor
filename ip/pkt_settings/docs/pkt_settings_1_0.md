<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_settings

Finds the settings of one block in the header of each packet. It listens to a stream and does not change or delay it.
[pkt_shell](../../pkt_shell/docs/pkt_shell_1_0.md) has one inside.

## Block diagram

```mermaid
flowchart LR
  stream(["s_axis<br/>listens only"]) --> pos["Position<br/>in the header"]
  stream --> start["Word 0<br/>is the header good?"]
  stream --> hop["Hop words<br/>find g_block_id"]
  stream --> regs["Settings registers<br/>g_settings_words"]
  pos --> hop
  hop -- "words until they come" --> regs
  start --> valid["Check"]
  hop -- "number of words" --> valid
  valid --> ovalid(["o_valid"])
  regs --> oset(["o_settings"])
```

## Timing

![Timing of the settings](pkt_settings_timing.svg)

H0 and H1 are the hop words, A0 is a setting of another block, B0 to B2 are those of this one.

- **`o_valid` is high from the first sample to the last word.** It rises in the clock after the last one of the
  settings: here with the first sample, earlier if settings of other blocks follow.
- **Look at it with the first sample.** Low there means that the block must not process the packet.
- **`o_taken`** is high while B0, B1 and B2 are on the bus, one bit for each. It has no register, so a block can still change the word.
- **`o_settings` changes one word at a time** as the header goes by, and then stays until the next packet.

`o_valid` stays low for a bad header, when the block is not on the route or is on it twice, when the number of settings
is not `g_settings_words`, and when the header ends too early.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_block_id` | `natural range 0 to 255` | `0` | Number of the block in the packet header |
| `g_settings_words` | `positive` | `1` | How many settings words the block has |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high |
| `s_axis_tdata` | in | `std_logic_vector(c_word_width-1 downto 0)` | The stream it listens to: data |
| `s_axis_tuser` | in | `std_logic_vector(c_tuser_width-1 downto 0)` | The stream: flags. Bit 0 marks a word that is not a sample, here those of the header |
| `s_axis_tlast` | in | `std_logic` | The stream: last word of the packet |
| `s_axis_tvalid` | in | `std_logic` | The stream: there is a word |
| `s_axis_tready` | in | `std_logic` | The stream: the word is taken. An input here, because another block drives it |
| `o_settings` | out | `std_logic_vector(g_settings_words*c_word_width-1 downto 0)` | The settings, word 0 in the lowest bits |
| `o_valid` | out | `std_logic` | The settings are complete and belong to this packet |
| `o_taken` | out | `std_logic_vector(0 to g_settings_words-1)` | Bit k is high in the clock in which word k of the settings goes by. Never for a word of another block |

## Known issues

- It does not tell why a packet cannot be used. The software only sees the error flag.

## Test

`python run.py "*pkt_settings*"`: random headers with 1, 3 and 20 settings, stalls, and headers with every kind of error.
