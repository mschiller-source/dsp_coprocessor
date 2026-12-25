<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_shell

What every processing block has around its core. The shell sends the header on, reads the settings of the block, applies
the gain control, and handles stalls, errors and flags. The core sees only samples and its settings, so a new block is
its mathematics and one shell.

## Block diagram

```mermaid
flowchart LR
  in1(["i_in_1"]) --> reg1["Register"] --> ctl["Packet<br/>control"]
  in2(["i_in_2"]) --> reg2["Register"] --> ctl
  reg1 -.-> set["pkt_settings"]
  ctl -- "samples" --> shin["Input shift<br/>shift_round"]
  set -- "o_settings" --> core
  shin --> core[["Core, not part<br/>of the shell"]]
  core -- "results" --> gain["Output gain, 2 DSPs<br/>and shift, shift_round"]
  gain --> fifo["FIFO<br/>64 words"]
  ctl -- "header" --> fifo
  fifo --> out(["o_out_1 (*)"])
```

(\*) With `g_two_outputs` this is `o_out_2`. A second FIFO then gives `o_out_1` a copy of the whole input packet. `i_in_2` is there
with `g_two_inputs`.

## The gain word

Settings word 0 of every block with this shell:

| Bits | Field | Effect |
| --- | --- | --- |
| 7:0 | input shift | First input times 2^-shift, then rounded to the width of the core |
| 15:8 | second input shift | The same for the second input |
| 23:16 | output shift | Result times 2^-shift, then rounded to 32 bits |
| 49:32 | output gain | Result times gain / 65536, before the output shift: -2 to almost 2 |

- Shifts are -16 to 15, and a negative one makes the samples larger. All of them round to even and saturate.
- With shifts of 0 and a gain of 65536 full scale stays full scale.
- With `g_separate_gains` this word is only for I, and settings word 1 is the same for Q.
- With `g_two_outputs` the first output is the input, bit for bit. Gain and output shift are for the second one.

## Settings that the block writes

A block that gets a part of its settings from AXI registers writes what it had into the header, so that software finds it in the header that comes
back. `i_write_mask(k)` has a 1 for each bit of settings word k that the block writes, and `i_write_data(k)` has the values. The values can depend
on the word itself, such as the number of a set: it is on `o_settings_word` in the clock in which `o_settings_taken(k)` is high, and `i_write_data(k)`
has to be there in the same clock. That is not the clock in which the word is on `i_in_1`, which is earlier. The settings that the core gets on
`o_settings` are those that came in.

What the block writes must still be true when the samples come, which can be much later. So it must not change

- in the clock of `o_settings_taken(k)`, and from then on until `o_settings_valid` rises, which is in the clock after the last word of the settings
- while `o_settings_valid` is high: until the last result, or until the shell refuses the packet

[pkt_fir](../../pkt_fir/docs/pkt_fir_1_0.md#loading) protects its set like this. Its number is in the last word of the settings, so there are no
clocks between the two.

## Timing

![Timing between shell and core](pkt_shell_timing.svg)

- **Each input has a register** that keeps its word until the shell takes it. Everything is decided behind it, so there is no path from an
  input straight to an output. The first sample, D0, is in this register while the shell checks the settings, and D1 waits outside.
- **`o_start`** comes at least 6 clocks before the first sample. The settings are stable from then on until `o_active` falls.
- **The core never stops.** It takes a sample whenever `o_valid` is high, and gives each result with `i_valid` at most
  `g_core_latency` clocks later. The shell takes samples only while its FIFO has room for all results on their way.
  A core can also keep a result back until the next one is ready or the packet ends, as the FIR does. That needs no more room.
- **One `i_last` for each `o_last`.** A core can give fewer results than it gets samples, but always the last one.
- **Latency of a block:** 17 clocks and that of its core, or 10 with `g_word_results`, where there is no output gain. Here D1 goes in during clock 21 and its result
  comes out in clock 49. A header word takes 6 clocks, and a sample that is only copied to the first output 4.
- **`g_buffered`** is for a core with memory of its own, like the FFT. It can give more or fewer results than it
  gets samples. It gets samples while `i_ready` is high, and up to 9 more after that. It gives results while `o_room` is
  high, and the last one at most `g_core_latency` clocks after that.

## Errors

| What | What happens |
| --- | --- |
| Settings missing, of another length, or refused with `i_settings_ok` | The header goes on, then one empty word with `last` and the error flag |
| The core sets `i_error` with `i_last` | The packet gets the error flag |
| Two inputs of different length | Cut to the shorter one, with the error flag |
| A shift or a result saturates | The packet goes on. The flag is set in its last word |
| The input packet has a flag | It is passed on |

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_block_id` | `natural range 0 to 255` |  | Number of the block in the packet header |
| `g_settings_words` | `positive` | `1` | Number of settings words, with the gain word |
| `g_two_inputs` | `boolean` | `false` | The block has a second input |
| `g_two_outputs` | `boolean` | `false` | The first output is a copy of the input, and the results go to the second one |
| `g_buffered` | `boolean` | `false` | The core has memory of its own, see above |
| `g_separate_gains` | `boolean` | `false` | I and Q have a gain word each |
| `g_core_latency` | `positive` |  | Clocks from `o_valid` to `i_valid`, at most 40 |
| `g_first_width` | `positive` | `c_data_width` | Bits of I and of Q for the first input of the core |
| `g_second_width` | `positive` | `c_coefficient_width` | The same for the second input |
| `g_result_width` | `positive` | `c_data_width` | Bits of I and of Q of a result |
| `g_result_headroom` | `natural` | `0` | Bits at the top of a result that are above full scale, for a core whose results can be larger than its inputs |
| `g_word_results` | `boolean` | `false` | The results are words from `i_word` and not samples, such as detections. They go out as they are, without output gain, with TUSER(0) set |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high |
| `i_in_1` | in | `t_stream` | First input stream. Its header has the settings |
| `o_in_1_ready` | out | `std_logic` | Its ready |
| `i_in_2` | in | `t_stream` | Second input stream |
| `o_in_2_ready` | out | `std_logic` | Its ready |
| `o_out_1` | out | `t_stream` | First output stream |
| `i_out_1_ready` | in | `std_logic` | Its ready |
| `o_out_2` | out | `t_stream` | Second output stream |
| `i_out_2_ready` | in | `std_logic` | Its ready |
| `o_settings` | out | `t_word_array(0 to g_settings_words-1)` | To the core: its settings. Word 0 is the gain word |
| `i_settings_ok` | in | `std_logic` | From the core: it can work with these settings. The shell looks at it in the clock after their last word was taken, the first one with `o_settings_valid`. So a core that checks them with a register can only do that with the words before the last one, as the FFT does |
| `o_settings_valid` | out | `std_logic` | To the core: the packet needs its settings. High from the clock after their last word to the last result, or until the packet is refused |
| `o_settings_taken` | out | `std_logic_vector(0 to g_settings_words-1)` | To the core: bit k is high in the clock in which word k of the settings goes by |
| `o_settings_word` | out | `t_word` | To the core: that word |
| `i_write_data` | in | `t_word_array(0 to g_settings_words-1)` | From the core: what it writes into its settings in the header, see above |
| `i_write_mask` | in | `t_word_array(0 to g_settings_words-1)` | From the core: the bits that it writes |
| `o_active` | out | `std_logic` | To the core: high from `o_start` to the last result |
| `o_start` | out | `std_logic` | To the core: a packet starts. One clock |
| `o_valid` | out | `std_logic` | To the core: there is a sample |
| `o_last` | out | `std_logic` | To the core: it is the last one of the packet |
| `o_first_i` | out | `signed(g_first_width-1 downto 0)` | To the core: first input, I |
| `o_first_q` | out | `signed(g_first_width-1 downto 0)` | To the core: first input, Q |
| `o_second_i` | out | `signed(g_second_width-1 downto 0)` | To the core: second input, I |
| `o_second_q` | out | `signed(g_second_width-1 downto 0)` | To the core: second input, Q |
| `i_ready` | in | `std_logic` | From the core: it can take samples. Only for `g_buffered` |
| `o_room` | out | `std_logic` | To the core: there is room for results. Only for `g_buffered` |
| `i_valid` | in | `std_logic` | From the core: there is a result |
| `i_last` | in | `std_logic` | From the core: it is the last one of the packet |
| `i_result_i` | in | `signed(g_result_width-1 downto 0)` | From the core: result, I |
| `i_result_q` | in | `signed(g_result_width-1 downto 0)` | From the core: result, Q |
| `i_word` | in | `t_word` | From the core: result, instead of the two above. Only for `g_word_results` |
| `i_saturated` | in | `std_logic` | From the core: this result is saturated |
| `i_error` | in | `std_logic` | From the core, with `i_last`: something is wrong with the packet |

## Known issues

- **One packet at a time.** The next packet comes in only when the last result of the one before is in the output FIFO.
  So between two packets a block is idle for its latency. That is 27 clocks for the NCO, but two
  frames for the [FFT](../../pkt_fft/docs/pkt_fft_1_0.md#known-issues).
- The flags come with the last word. The samples before it have left by then.
- The header of the second input is thrown away. If two packets meet in a block, only the settings in the first
  one count.
- `g_buffered` and `g_two_outputs` cannot be used together, and neither can `g_word_results` and `g_two_outputs`.
- With `g_word_results` the output gain and shift in the gain word have no effect, but values that are not allowed are still refused.

## Test

It has no testbench of its own. The tests of all processing blocks run through it.
