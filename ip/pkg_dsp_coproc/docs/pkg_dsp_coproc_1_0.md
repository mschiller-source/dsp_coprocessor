<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkg_dsp_coproc

A package with what every block shares: the stream between blocks, and the packet header. The
[requirements](../../../docs/requirements.md#4-packet) describe each field of the header.
`dsp_coproc_python/packet_1_0.py` is the same definition for software.

## Block diagram

A packet, one word of 64 bits per clock:

```mermaid
flowchart LR
  subgraph header ["Header, tuser(0) = 1"]
    direction LR
    common["Common<br/>8 words"] --> hops["Hops<br/>1 word for each block"]
    hops --> settings["Settings<br/>as many as each block needs"]
  end
  settings --> samples["Samples<br/>I in 31:0, Q in 63:32"]
  samples --> last["Last word<br/>tlast, flags in tuser"]
```

Each hop word says where the settings of its block start and how many there are.

## Inputs and outputs

The stream, `t_stream`. Its ready is a signal of its own, because it goes the other way.

| Field | Type | Description |
| --- | --- | --- |
| `data` | `t_word`, 64 bits | A header word, a sample with 32 bit I and Q, or a result of another kind |
| `user(0)` | bit | The word is not a sample: it belongs to the header, or is a result of another kind, such as a detection. All of its 64 bits go to memory, whatever the format of samples is |
| `user(1)` | bit | With `last`: a block saturated somewhere in this packet |
| `user(2)` | bit | With `last`: a block found an error in this packet |
| `last` | bit | The last word of the packet |
| `valid` | bit | There is a word |

The functions:

| Function | Parameter | Result |
| --- | --- | --- |
| `f_memory_size` | `t_memory_format` | Bits of a sample in this format, in units of 4 |
| `f_header_start` | Word 0 | `t_header_start`: version, number of hops, length, entry |
| `f_metadata` | Words 0 to 7 | `t_metadata`: tag, time, frequency, sample rate, source |
| `f_hop` | A hop word | `t_hop`: block number, destinations, where the settings are |
| `f_gain` | The first settings word of a block | `t_gain`, see [pkt_shell](../../pkt_shell/docs/pkt_shell_1_0.md) |
| `f_header_ok` | `t_header_start` | This version of the hardware can process the header |
| `f_settings_ok` | `t_header_start`, `t_hop` | The settings are inside the header, behind the hops |

## Known issues

- No block changes the common words. Behind an NCO or a block that changes the sample rate, the frequency and the sample
  rate in them are still those at the input of the route. Software
  [works out](../../../docs/requirements.md#sample-rate-time-and-frequency-of-the-results) those of the results.
- A route has at most 16 blocks. More need another version of the header.

## Test

`python run.py "*pkg_dsp_coproc*"` compares the VHDL with the Python definition for random and for bad headers.
