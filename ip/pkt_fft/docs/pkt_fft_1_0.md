<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_fft

Processing block with a streaming FFT or inverse FFT of 8 to 8192 points, one sample per clock. Every packet can have another size
and direction.

## Block diagram

```mermaid
flowchart LR
  in(["i_in"]) --> wait["fifo_sync<br/>N/4 words"] --> shell1["pkt_shell<br/>header,<br/>input shift"]
  shell1 --> frames["Frames<br/>FIFO, overlap,<br/>zeros at the end"]
  frames --> stages["13 stages<br/>see below"]
  stages --> reorder["fft_reorder<br/>normal order,<br/>3 frames"]
  reorder --> shell2["pkt_shell<br/>output gain<br/>and shift"]
  shell2 --> out(["o_out"])
```

The inverse is the same transform with I and Q exchanged in front of the stages and behind them, in front of the memory of
`fft_reorder`.

The stages work in pairs (radix 2^2), with one complex multiplication behind each pair. The last pair needs none:

```mermaid
flowchart LR
  a["Butterfly<br/>4096"] --> ta["Twiddle"]
  ta --> b["Butterfly<br/>2048"] --> c["Butterfly<br/>1024, -j"] --> tb["Twiddle"]
  tb --> more["4 more pairs with twiddle"]
  more --> y["Butterfly<br/>2"] --> z["Butterfly<br/>1, -j"]
```

The number is the distance of the two samples that a butterfly combines. A smaller size bypasses the first ones.

| Part | What it does |
| --- | --- |
| `fft_core` | Makes the frames and holds the stages |
| `fft_butterfly` | One stage with its memory, shift, rounding and saturation |
| `fft_twiddle` | Multiplies by the twiddle factors, 18 bits, from a quarter of a circle |
| `fft_reorder` | Puts the results in the order of their frequency |

## Settings

`Fft` in `blocks_1_0.py` makes these words.

| Word | Bits | Field |
| --- | --- | --- |
| 0 | | [Gain word](../../pkt_shell/docs/pkt_shell_1_0.md#the-gain-word) |
| 1 | 7:0 | Size as a power of 2: 3 to 13 |
| 1 | 8 | Inverse transform |
| 1 | 9 | The output starts at the most negative frequency instead of 0 |
| 1 | 10 | The input starts at the most negative frequency instead of 0, for an inverse transform |
| 1 | 31:16 | Overlap: each frame starts with this many samples of the one before. Up to 4096, and less than the size |
| 1 | 47:32 | First output of each frame that is sent |
| 1 | 63:48 | Number of outputs of each frame that are sent |
| 2 | 25:0 | Right shift behind each stage, 2 bits each: 0 to 3. Bits 1:0 are for the last stage, bits 25:24 for the first one of 8192 points |

- **Scaling:** each stage can double the values. A shift of 1 in every stage cannot overflow, as long as no sample has a
  magnitude above full scale, and gives 1/N of the sum. For signals like noise a shift in every second stage keeps more bits.
  Every shift rounds to even and saturates, and saturation sets the flag.
- **Order:** input and output are in normal order.
- **Overlap/save** with a reference of L samples: overlap = L - 1 in the forward transform, and first output = L - 1, number =
  N - L + 1 in the inverse one.
- **Ends of a packet:** the overlap of the first frame is zeros, and zeros fill up the last frame.

## Precision

27 bit data and 18 bit twiddle factors, one DSP for each real multiplication. In the model of 8192 points the noise is 105 dB below
the signal, and the spurs of a tone are more than 110 dB below it. The twiddle factors set this limit. The data path alone would
reach 133 dB.

## Timing

| What | Clocks |
| --- | --- |
| Rate | One sample per clock, in and out, for all sizes |
| Last sample in to last result out | 2N + 179 for N points, measured with 8, 128, 1024 and 8192 |

**Overlap:** a frame of N samples with an overlap of M takes N clocks for N - M new samples, so the input can take (N - M)/N samples per
clock on average. While the core repeats the overlap it takes none. What comes meanwhile waits in a FIFO at the input, for a quarter of the
largest size. That is enough for every overlap, so samples that come in a steady flow at up to that rate never have to wait, and the blocks
in front of the FFT do not have to stop.

The stages never stop. The last sample of a frame waits until there is memory for all of its results. So a stall at the
output stops the input at the end of a frame, not at once.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_block_id` | `natural range 0 to 255` |  | Number of the block in the packet header |
| `g_max_log2` | `positive` | `13` | The largest size is 2\*\*g_max_log2, 4 to 13 |
| `g_buffers` | `positive` | `3` | Frames of the largest size in the output memory. 3 are needed for full speed. With 2 it takes 2 UltraRAMs less, and frames of 8192 are 1 % slower |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high |
| `i_in` | in | `t_stream` | Input stream |
| `o_in_ready` | out | `std_logic` | Its ready |
| `o_out` | out | `t_stream` | Output stream: the header, then frame after frame |
| `i_out_ready` | in | `std_logic` | Its ready |

## Known issues

- **Short packets are slow.** The next packet waits until the last result of the one before has left. With 8192 points that is some
  16,600 clocks, 47 µs at 350 MHz, after each packet. Use packets of many frames.
- **The output is always whole frames**, so it can be longer than the input.
- **Software has to choose the shifts.** They are fixed for a packet. There is no block floating point, and the only sign of an
  overflow is the flag at the end.
- The overlap is at most half of the largest size, 4096. A smaller size can overlap by all but one of its samples.
- The results are smaller than exact ones by 8e-6 for each twiddle factor on their way, the same for all outputs.

## Size

As part of the routed [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#size):
6,213 LUTs, 10,331 registers, 9 block RAMs, 10 UltraRAMs and 26 DSPs for up to 8192 points.

## Test

`python run.py "*pkt_fft*"` compares it with the Python model, bit for bit, for all sizes and modes, and the model with numpy.
