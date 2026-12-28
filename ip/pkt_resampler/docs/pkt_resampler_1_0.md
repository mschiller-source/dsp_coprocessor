<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_resampler

Processing block with an arbitrary resampler. It changes the sample rate by any ratio, whole or not: down by any factor to almost 256, for
example from 30.72 to 20.46 MSPS, or up by any factor to 2. A ratio very close to 1 makes up for an oscillator that is a little too fast or
too slow. The usual place is behind [pkt_fir](../../pkt_fir/docs/pkt_fir_1_0.md), which gets close to the right rate and takes away what would
alias at the new one. The resampler itself only interpolates.

## Block diagram

```mermaid
flowchart LR
  in(["i_in"]) --> shell["pkt_shell<br/>input shift, output gain"]
  shell -- "24+24 bits" --> fifo["FIFO<br/>32 samples"] --> hb["Half-band filter<br/>twice the sample rate<br/>2 x 16 DSPs"]
  shell -- "step, start,<br/>number of results" --> pos["Position of the<br/>next result, 56 bits<br/>behind the point"]
  pos -- "wait for a<br/>second result" --> fifo
  hb -- "2 samples<br/>per clock" --> far["Farrow filter<br/>8 taps, order 4<br/>2 x 24 DSPs"]
  pos -- "nu: where between<br/>two samples" --> far
  far -- "26+26 bits" --> shell
  shell --> out(["o_out"])
```

The Farrow filter, for I and for Q. All of its coefficients are constant, and the position only comes in at the end:

```mermaid
flowchart LR
  w(["8 samples around<br/>the position"]) --> v4["4 DSPs: v4"] & v3["4 DSPs: v3"] & v2["4 DSPs: v2"] & v1["4 DSPs: v1"] & v0["4 DSPs: v0"]
  v4 --> h3["* nu + v3"]
  v3 --> h3 --> h2["* nu + v2"]
  v2 --> h2 --> h1["* nu + v1"]
  v1 --> h1 --> h0["* nu + v0"]
  v0 --> h0 --> y(["result"])
```

- **Why two filters:** an interpolator needs many taps for signals close to half of the sample rate, and in a Farrow filter each tap
  is there once for every power of nu. At twice the sample rate 8 taps are enough. A Farrow filter alone with as many DSPs has
  12 taps and order 5. Designed for signals up to 0.3 of the input rate it is 8 dB worse than this one, and of no use at 0.4. Designed for
  up to 0.4 it is 38 dB worse there, and 46 dB worse up to 0.3.
- **Symmetry:** two samples that have the same coefficient, or the negative one, are added or subtracted in front of the multiplier,
  in the DSP.
- **Two results from one sample:** with a step below 1 the next result can still lie before the same newest sample. The filters keep their samples
  in a clock without a new one, so the second result needs no more DSPs, only one more clock. The next sample waits in the FIFO for so long.
- **The core knows nothing of packets with headers.** `resampler_core_1_0` can be used without `pkt_shell`, for example in the FPGA of a radio.

## Settings

`resampler_hop` in `blocks_1_0.py` makes these words, and `Resampler.between(30.72e6, 20.46e6)` works them out from the sample rates.

| Word | Bits | Field |
| --- | --- | --- |
| 0 | | [Gain word](../../pkt_shell/docs/pkt_shell_1_0.md#the-gain-word) |
| 1 | 63:0 | Step: input samples for each result, times 2^56. 2^56 is the same rate, 2^55 twice the rate and the smallest one that is allowed. Up to almost 256 |
| 2 | 63:0 | Start: position of the first result, in input samples times 2^56, after the first position that is possible |
| 3 | 31:0 | Results: the packet gets exactly this many, and what comes behind them is dropped. 0: all there are |
| 3 | 63:32 | 0 |

The step is rounded to 2^-56 samples. For 512 / 341, or any other ratio that is not exact, the error after an hour at 450 MHz is less than
1/80000 of a sample. `Resampler.after` works out the start of each packet without adding up errors.

## Which results come out

- **Result m is the signal at the position 17 + start + m \* step**, where 0 is the first sample of the packet. It needs the samples from
  17 before that position to 18 behind it.
- **Only results that have all of their samples come out.** So nothing from before the packet is in them, and a packet of n samples gives
  about (n - 35) / step results. `Resampler.count` has the exact number.
- **Exactly as many as wanted:** with word 3 a packet ends with this result, however many samples come behind those that it needs. If there are
  fewer results they all come out, and the last one has the error flag.
- **A packet that is too short for a result** ends with one empty word with the error flag.
- **A long signal in several packets:** let each packet start with the last 35 samples of the one before, and give it the settings
  `resampler.after(first)`, where `first` is the number of its first sample in the signal. The results are then the same as those of one
  long packet, bit for bit. The number of results changes from packet to packet. `DownConverter` in `down_converter_1_0.py` does this
  together with the NCO and the FIR.
- **Packets with the same number of results,** for buffers of a fixed size: `resampler.part(first, results, multiple)` gives the first sample, the
  number of samples and the settings of the packet with these results. The packet starts at a multiple of `multiple` samples, for example one
  that the DMA can read without shifting bytes, and the start makes up for the rest.
- **A step that changes,** for an oscillator that drifts: add up the position of the next result as an integer, `position += results * step`. Then
  the next packet, with another step, goes on exactly there, without a gap or a jump:

```python
first = position // ONE_SAMPLE // 32 * 32
settings = Resampler(step, position - first * ONE_SAMPLE, results)
packet = signal[first:first + settings.samples(results)]
```

## Quality

![Error of the simulated resampler, and a signal before and after it](resampler.png)

| Highest frequency, relative to the input rate | Largest error |
| --- | --- |
| 1/3 | -85 dB |
| 0.35 | -81 dB |
| 0.375 | -80 dB |
| 0.4 | -77 dB |
| 0.42 | -59 dB |
| 0.45 | -22 dB |

- **The error has everything in it** that keeps a result from being the value of the signal at its position: the gain that is not quite 1, and the
  images of the signal around the multiples of the input rate, which alias to other frequencies.
- **Where the images land** depends on the ratio. The largest ones are around twice the input rate. With 512 / 341 they alias to 60 kHz beside
  each tone, which is what the plot shows at the foot of the strong tones.
- **From 30.72 to 20.46 MSPS** 1/3 of the input rate is 10.24 MHz, a little more than half of the output rate. So all that the output rate can
  hold has an error of -85 dB at most.
- **Below a ratio of about 1.25** the outer part of the output spectrum is above 0.4 of the input rate, and signals there have strong images
  inside the band. So the filter in front has to remove everything above 0.42 of the input rate, and not only what is outside of the
  output rate. `DownConverter` designs it that way. The band that is left is about 64 % of the output rate at a
  ratio of 1, 70 % at 1.1, 77 % at 1.2, and 80 to 86 % from 1.25 up. Decimate less in the FIR for more.
- **When the rate goes up** the errors are the same. All images of the input rate that are inside the new band stay there, so the filter in front
  has to remove everything above 0.42 of the input rate here too. The band stays about 64 % of the *input* rate: a higher rate brings no
  more bandwidth.
- The coefficients and how they were found are in `resampler_coefficients_1_0.py`.

## Number formats

| What | Bits |
| --- | --- |
| Samples | 24 |
| Coefficients | 18, 131072 would be 1 |
| Between the filters, and the result | 26, two of them above full scale |
| nu | 18: the position is exact to 2^-19 of an input sample |

A result can be larger than every sample, up to 2.4 times for the worst signal there is. Nothing overflows inside. If the output would
saturate, use an output shift of 1 or 2.

## Timing

![Timing of a short packet](pkt_resampler_timing.svg)

- **The input takes one sample per clock** for steps from 1 up, unless the output has to wait.
- **Below 1 the output is the limit,** with one result per clock: at a step of 0.8 the input takes 0.8 samples per clock, and at 0.999999 it
  waits for one clock in a million.
- **A result waits for the next one**, or for the end of the packet, because only then it is known whether it is the last one.
- The latency is 56 clocks from the last sample that a result needs, and the time until the next result.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_block_id` | `natural range 0 to 255` |  | Number of the block in the packet header |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high |
| `i_in` | in | `t_stream` | Input stream |
| `o_in_ready` | out | `std_logic` | Its ready |
| `o_out` | out | `t_stream` | The header, then the results |
| `i_out_ready` | in | `std_logic` | Its ready |

## Known issues

- **It cannot raise the sample rate more than to twice the rate.** A step below 1/2 is refused, and the packet ends with the error flag.
- **It does not filter.** What is in the input above half of the output rate aliases. `DownConverter` designs the FIR for the output rate.
- **The step cannot change inside a packet.** A clock that drifts needs a new packet with a new step from time to time.
- **The header goes on as it came in.** Its time, sample rate and number of samples are those of the input of the route.
  [`Flow`](../../../docs/requirements.md#sample-rate-time-and-frequency-of-the-results) works out those of the results.
- **A packet that is too short looks like one with a wrong step:** one empty word with the error flag. Compare its length before sending it.
- **This block cannot be on only one of the ways of two streams that part and meet again.** The route can hang, see
  [pkt_router](../../pkt_router/docs/pkt_router_1_0.md#streams-that-part-and-meet-again). The Python driver refuses it.

## Size

As part of the routed [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#size):
2,204 LUTs, 6,595 registers and 84 DSPs, 2 of them for the gain. 874 of the LUTs are shift registers.

## Test

`python run.py "*pkt_resampler*"` compares it with the Python model, bit for bit, for all kinds of steps and starts, and with the exact values of
tones. It draws the plot above in `vunit_out/resampler.png`. `down_converter_new_rate` is a test of the resampler behind the FIR in
[dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#test).
