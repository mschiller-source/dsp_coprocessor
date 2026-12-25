<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_nco

Processing block with a numerically controlled oscillator. The first output is the input unchanged. The second one has
exp(2j \* pi \* phase) for each sample, with the cosine in I and the sine in Q, 18 bits each. Both together go to the
multiplier to shift a signal in frequency.

## Block diagram

```mermaid
flowchart LR
  in(["i_in"]) --> shell["pkt_shell"]
  shell -- "start, sample valid" --> step["Phase step<br/>48 bits, + growth"]
  step --> phase["Phase<br/>48 bits"]
  shell -- "seed" --> random["Random numbers<br/>xorshift, 64 bits"]
  phase --> add(("+"))
  random -- "dither, 0 to 48 bits" --> add
  add -- "upper 29 bits" --> sincos["nco_sincos"]
  sincos -- "18+18 bits" --> shell
  shell --> out1(["o_out_1<br/>the input"])
  shell --> out2(["o_out_2<br/>cosine, sine"])
```

`nco_sincos` reads one table twice in each clock, and corrects the two values with each other:

```mermaid
flowchart LR
  p(["Phase"]) -- "10 bits" --> rom["Quarter sine<br/>1024 x 18 bits<br/>one dual-port RAMB18"]
  p -- "17 bits" --> d["Distance d<br/>1 DSP"]
  rom -- "port A: s" --> sine["s + c * d<br/>1 DSP"]
  rom -- "port B: c" --> sine
  rom -- "s and c" --> cosine["c - s * d<br/>1 DSP"]
  d --> sine
  d --> cosine
  p -- "2 bits" --> quadrant["Quadrant<br/>exchange, signs"]
  sine --> quadrant
  cosine --> quadrant
  quadrant --> out(["I, Q"])
```

## Settings

2^48 is a full turn. `Nco.tuned` in `blocks_1_0.py` makes these words from a frequency in Hz.

| Word | Bits | Field |
| --- | --- | --- |
| 0 | | [Gain word](../../pkt_shell/docs/pkt_shell_1_0.md#the-gain-word), for the second output |
| 1 | 47:0 | Phase step for each sample: frequency / sample rate \* 2^48. Negative for a negative frequency |
| 2 | 47:0 | Phase of the first sample |
| 3 | 47:0 | What the phase step grows by with each sample, for a linear chirp. Can be negative |
| 4 | 5:0 | Dither: 0 for none, or the number of random bits, 1 to 48, added to the phase of each sample |
| 4 | 63:32 | Seed of the random numbers |

- **Resolution:** 0.44 µHz at 125 MSPS.
- **Start:** every packet starts at the phase in its header, and the phase moves only when a sample does. To go on from the packet
  before, software works out the settings that follow: `Nco.after`.

## Spurs and dither

![Spectrum of the simulated NCO](nco.png)

- **SFDR:** no spur can be above -101.9 dB at any frequency, because no sample is further than that from the exact one. The worst case
  found is 104.4 dB, at 1/8 of the sample rate. A frequency that does not repeat after a few samples has about 130 dB.
- **Why the correction:** the sine is the slope of the cosine and the other way round, so 17 more bits of the phase correct
  both to the first order. The same table without it would have spurs at -72 dB, and dither alone would leave noise at -60 dB.
- **Dither** helps at the frequencies that repeat. 29 bits are the best choice: the worst cases found go from 104.4 dB to
  111 dB or more, for 1 dB more noise. From 31 on each bit adds 6 dB of noise.

## Timing

![Timing of the two outputs](pkt_nco_timing.svg)

- **The two outputs are not in step.** Sample n on one belongs to sample n on the other, but the first output
  is 21 clocks ahead: 3 clocks of latency, and 24 for the oscillator.
- The block that takes both waits for the later one. The FIFOs in the shell hold the difference, so nothing stalls.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_block_id` | `natural range 0 to 255` |  | Number of the block in the packet header |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high |
| `i_in` | in | `t_stream` | Input stream. Its samples set the pace and are not used |
| `o_in_ready` | out | `std_logic` | Its ready |
| `o_out_1` | out | `t_stream` | The input, unchanged |
| `i_out_1_ready` | in | `std_logic` | Its ready |
| `o_out_2` | out | `t_stream` | The header, then a value of the oscillator for each sample |
| `i_out_2_ready` | in | `std_logic` | Its ready |

## Known issues

- **The same seed gives the same random numbers in every packet.** Software that adds up packets should give each one another seed,
  or the dither adds up too.
- The frequency cannot change inside a packet, other than as a linear chirp.
- The amplitude is 131071 / 131072 of full scale.
- The two outputs must not meet again behind different delays, see
  [pkt_router](../../pkt_router/docs/pkt_router_1_0.md#streams-that-part-and-meet-again). The Python driver refuses such a route.

## Size

As part of the routed [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#size):
1,223 LUTs, 1,512 registers, half a block RAM and 5 DSPs, 2 of them for the gain.

## Test

`python run.py "*pkt_nco*"` compares it with the Python model, bit for bit, and measures the spectrum. It draws the plot above
in `vunit_out/nco.png`.
