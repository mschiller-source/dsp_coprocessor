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
- **The core knows nothing of packets with headers.** `resampler_core_1_0` can be used without `pkt_shell`. For the FPGA of a radio there is
  a smaller one, see [A stream that never ends](#a-stream-that-never-ends).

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
- **The step cannot change inside a packet.** A clock that drifts needs a new packet with a new step from time to time. In
  [resampler_stream](#a-stream-that-never-ends) it can.
- **The header goes on as it came in.** Its time, sample rate and number of samples are those of the input of the route.
  [`Flow`](../../../docs/requirements.md#sample-rate-time-and-frequency-of-the-results) works out those of the results.
- **A packet that is too short looks like one with a wrong step:** one empty word with the error flag. Compare its length before sending it.
- **This block cannot be on only one of the ways of two streams that part and meet again.** The route can hang, see
  [pkt_router](../../pkt_router/docs/pkt_router_1_0.md#streams-that-part-and-meet-again). The Python driver refuses it.

## A stream that never ends

`resampler_stream_1_0` has the same filters, without packets. It is for the FPGA of a radio whose oscillator is a little too fast or too slow: the
samples come from the converter without an end, the step is very close to 1, and it changes from time to time, when somebody has measured the
oscillator again.

```mermaid
flowchart LR
  in(["i_i, i_q<br/>16 bits"]) --> hb["Half-band filter<br/>17 DSPs"]
  step(["i_step<br/>i_change"]) --> pos["Position of the<br/>next result, 56 bits<br/>behind the point"]
  pos -- "wait for a<br/>second result" --> in
  hb -- "22 bits, first the two<br/>samples of I, then of Q" --> wi["Window of I"] & wq["Window of Q"]
  wi & wq -- "one after<br/>the other" --> far["Farrow filter<br/>24 DSPs"]
  pos -- "nu, the same<br/>for I and Q" --> far
  far --> round["Rounded to<br/>16 bits"] --> out(["o_i, o_q"])
  pos --> change(["S0, P0, step"])
```

- **I and Q share the filters.** So a sample takes two clocks, and half of the DSPs are enough. For 61.44 MSPS the clock needs at least 122.9 MHz. It is
  made for 200 MHz.
- **The words are narrower:** 20 bits in the filters and 22 between them, so that each multiplier fits into one DSP48E1 of a 7 series FPGA, which has
  25 x 18 bits.
- **There is no way to stop the results.** Whoever takes them has to be fast enough. `o_ready` stops the samples, for two clocks after each one.

### Positions

**Result S is the value of the signal at the position P(S)**, counted in samples from the reset on:

    P(0) = 17
    P(S + 1) = P(S) + the step in use at result S

Nothing is rounded in it, ever. From one change of the step to the next one it is `P(S) = P0 + (S - S0) * step`, exact to the last of the 56 bits. S0, P0 and
the step are at the output, and change together in one clock. With them a program can work out later, to the bit, where each result was.

The filter itself gets the first 19 bits behind the point, so a result is at most 2^-19 samples before its position. This error does not
add up.

### A new step

1. Put it on `i_step`, and set `i_change` to 1.
2. It is used from the next result on whose number is a multiple of `g_period`. That is decided in one single clock, that of the last result
   before it. If `i_change` comes later, the step before stays in use for another period.
3. `o_changed` is 1 for a clock: the one in which result S0 is at the output. From this clock on S0, P0 and the step are the new ones.
4. Set `i_change` to 0, for at least one clock. Until then the same step is not taken again.

The first step is what is at `i_step` in the first clock after a reset. It gives no `o_changed`. An `i_change` that is already 1 then is for result
`g_period`.

### Timing

![Samples and results, with a change of the step](resampler_stream_timing.svg)

With a step of 0.75 some samples have a second result. The next ones wait for it, as x37 does here. With 1.25 some samples have no result, which is the
gap between y7 and y8.

- **Latency:** 46 clocks from the one in which the last sample that a result needs is taken. It is always the same, but for a second result from
  the same sample, which comes 2 clocks later.
- **The first result** needs samples 0 to 35.
- **In a radio with 61.44 MSPS and a clock with 200 MHz** a sample comes every 3.25 clocks and takes 2, so there is room for any step from 0.62 on. In the
  simulation, with steps up to 50 ppm from 1, at most 2 samples waited in the FIFO in front of it. More only if they were there at the reset.

### Its generics and ports

| Generic | Type | Default | Description |
| --- | --- | --- | --- |
| g_period | `positive` | `7680` | The step can change at results with a number that is a multiple of it |

| Port | Direction | Type | Description |
| --- | --- | --- | --- |
| i_clk | in | `std_logic` | Clock |
| i_reset | in | `std_logic` | Synchronous reset, active high. One clock is enough |
| i_step | in | `unsigned(63 downto 0)` | Samples for each result, times 2^56. Must stay as it is while `i_change` is 1 |
| i_change | in | `std_logic` | A new step waits |
| o_changed | out | `std_logic` | One clock: the new step is in use |
| o_change_number | out | `unsigned(63 downto 0)` | S0: number of the first result with the step in use |
| o_change_whole | out | `unsigned(63 downto 0)` | P0: its position, whole samples. 17 after a reset |
| o_change_fraction | out | `unsigned(55 downto 0)` | P0: the 56 bits behind the point |
| o_step | out | `unsigned(63 downto 0)` | The step in use |
| o_count | out | `unsigned(63 downto 0)` | Number of results before this clock. While `o_valid` is 1 it is the number of the result at the output |
| i_valid | in | `std_logic` | There is a sample |
| o_ready | out | `std_logic` | It is taken. 0 during a reset |
| i_i, i_q | in | `signed(15 downto 0)` | The sample |
| o_valid | out | `std_logic` | A result, never two clocks in a row |
| o_new_step | out | `std_logic` | This is result S0 of a change. The same as `o_changed` |
| o_i, o_q | out | `signed(15 downto 0)` | The result, rounded to the nearest number, or the even one from the middle |
| o_saturated | out | `std_logic` | I or Q was too large, and is the largest or smallest number that fits. Only while `o_valid` is 1 |

### Accuracy

The error of the filters, with their coefficients of 18 bits:

| Highest frequency, relative to the rate | Largest error | Mean error |
| --- | --- | --- |
| 1/3 | -85 dB | -87 dB |
| 0.35 | -81 dB | -87 dB |
| 0.386 | -80 dB | -82 dB |

The largest one is for the worst position between two samples, and the mean one over all of them. Both are for the worst frequency up to the one in the
table. The frequency 0.386 itself has -80 and -86 dB.

The rounding comes on top. It was measured with the model and the exact values of tones and of noise, in 26,000 results with a step 50 ppm below 1, so
that they are at all places between two samples. 1 LSB is the last of the 16 bits of a sample. All values are for I, and the same for Q:

- **The rounding inside the filters** has a deviation of only 0.026 LSB, and is always below 0.17 LSB. More than 20 bits would gain nothing.
- **Noise** from 0 to 0.386 of the rate, with a deviation of 6000 LSB: the results have an error with a deviation of 0.46 LSB. That is the rounding of the samples to
  16 bits (0.29), that of the results (0.29), and the filters. A converter with 12 bits has 4.6 LSB of its own.
- **A tone of nearly full scale** at 0.37 of the rate, where the filters are at their worst: the results are up to 4.3 LSB from the exact values. That is
  1/7000 of the tone.

### Known issues of the stream

- **It does not check the step.** The results are right for any step up to 254 (tested from 0.02 on), but a small one needs many clocks for a sample. The block
  around it has to refuse what the radio cannot need.
- **There is no output for the number of samples.** The position P0 of a change is the way to find out where the results are.

### Size of the stream

Alone in an XC7K325T-2 (Vivado 2026.1, placed and routed, without the wires to other blocks):

| Clock | Setup slack | DSP48E1 | LUTs | Registers | Block RAMs |
| --- | --- | --- | --- | --- | --- |
| 200 MHz | +2.06 ns | 41 | 667, of which 334 are shift registers | 4,186 | 0 |
| 222 MHz | +1.43 ns | 41 | 667 | 4,186 | 0 |
| 286 MHz | +0.77 ns | 41 | 676 | 4,186 | 0 |

Vivado stops when the timing is met, so these are not limits.

- **The cascades have 9, 8, and 5 times 4 DSPs,** and 4 DSPs are on their own. So each one fits into a DSP column, wherever it is.
- **Each cascade has registers of its own for its samples,** and each of the last 4 DSPs one for nu. The placer can put them next to the DSPs. That is worth
  most in a full FPGA, where the cascades are far apart.
- **The reset only goes to what controls the filters.** The samples in them do not need one.

## Size

As part of the routed [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#size):
2,346 LUTs, 6,818 registers and 84 DSPs, 2 of them for the gain. 875 of the LUTs are shift registers.

## Test

`python run.py "*pkt_resampler*"` compares it with the Python model, bit for bit, for all kinds of steps and starts, and with the exact values of
tones. It draws the plot above in `vunit_out/resampler.png`. `down_converter_new_rate` is a test of the resampler behind the FIR in
[dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#test).

`python run.py "*resampler_stream*"` compares the stream with `resampler_stream_1_0.py`, bit for bit: any steps, pauses and resets, a new step in each clock
around a boundary, results exactly at a sample and 2^-56 beside it, the largest signals there are, the 64 bits of the counters, and 61.44 MSPS from
a FIFO at 200 MHz. In every clock it looks at whether S0, P0 and the step belong together. `python -m unittest dsp_coproc_python.test_resampler_stream_1_0`
compares the model with exact values.
