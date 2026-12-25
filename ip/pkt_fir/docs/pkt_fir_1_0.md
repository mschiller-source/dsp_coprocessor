<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_fir

Processing block with a decimating FIR filter. It has symmetric, real coefficients of 18 bits, the same for I and Q, and gives
one result for each D samples. More decimation means more taps from the same DSPs:

| Decimation D | 1 | 2 | 4 | 8 | 16 | any from 1 to 16 |
| --- | --- | --- | --- | --- | --- | --- |
| Taps with 32 DSPs for I and 32 for Q | 64 | 128 | 256 | 512 | 1024 | 2 \* `g_num_dsps` \* D |
| Coefficients to load | 32 | 64 | 128 | 256 | 512 | `g_num_dsps` \* D |

Software loads up to 8 sets of coefficients. The decimation belongs to the set, so the header of a packet only chooses a set.

## Block diagram

```mermaid
flowchart LR
  in(["i_in"]) --> shell["pkt_shell<br/>input shifts, output gains"]
  axil(["i_axil"]) --> regs["Registers and<br/>loading rules"]
  regs -- "set is loaded,<br/>decimation, shift" --> shell
  regs --> memory["Coefficients<br/>8 sets, block RAM"]
  shell -- "26+26 bits" --> core["fir_core<br/>samples and DSPs"]
  memory --> core
  core -- "27+27 bits" --> shell
  shell --> out(["o_out"])
```

Inside `fir_core`, with 32 DSPs each for I and Q. A tap takes D coefficients in turn, one with each sample:

```mermaid
flowchart LR
  x(["x"]) --> f["Forward line<br/>32 taps, a delay of<br/>D samples between them"]
  f -- "last tap" --> r["Turns each block<br/>of D samples round"]
  r --> b["Backward line<br/>from the last tap<br/>to the first"]
  f -- "newer sample<br/>of each tap" --> dsp["32 DSPs<br/>(newer + older) * h"]
  b -- "older sample<br/>of each tap" --> dsp
  h(["Coefficients"]) --> dsp
  dsp -- "2 cascades" --> acc["Sum over D clocks<br/>54 bits"]
  acc --> round["Shift and round<br/>shift_round"] --> y(["y"])
```

- **Symmetry:** the two samples that have the same coefficient are added in front of the multiplier, in the DSP.
- **Delay lines:** the samples go past all taps, and then back. They are in small memories made of LUTs, because every DSP needs two new
  samples in each clock.
- **DSP cascades:** the products are added from DSP to DSP, in cascades of 16. `fir_core_1_0.vhd` says how the delay lines
  make up for the clock that each DSP in a cascade is later than the one before.

## Settings

`fir_hop` in `blocks_1_0.py` makes these words.

| Word | Bits | Field |
| --- | --- | --- |
| 0 | | [Gain word](../../pkt_shell/docs/pkt_shell_1_0.md#the-gain-word) for I |
| 1 | | Gain word for Q, with shifts and a gain of its own |
| 2 | 15:0 | Set |
| 2 | 23:16 | The block writes this: the decimation of the set, or 0 if it was not loaded |
| 2 | 47:32 | The block writes this: `g_num_dsps` |

The header of a packet does not choose the decimation, it comes with the set. So the block writes the one that it uses into the header as it
goes by, whatever software had there. Software reads it in the header that comes back, or lets
[`Flow`](../../../docs/requirements.md#sample-rate-time-and-frequency-of-the-results) work out the sample rate and the times of the results.

## Which results come out

- **The first 2 \* `g_num_dsps` results are dropped**, 64 with 32 DSPs. They would have samples from before the packet in them. This
  is the number of taps divided by the decimation, so it does not depend on the decimation.
- **Samples behind the last whole block of D give no result.** A packet of n samples gives floor(n / D) - 2 \* `g_num_dsps` results.
- **A packet that is too short for a result** ends with one empty word with the error flag.
- **A long signal in several packets:** let each packet start with the last samples of the one before, as many as there are taps,
  and move on by a multiple of D. The results are then the same as those of one long packet, bit for bit. `DownConverter` in
  `down_converter_1_0.py` does this together with the NCO. With dither in the NCO only its noise differs.
- **Time:** result m of a packet, from 0 up, belongs to the time of input sample (`g_num_dsps` + 1 + m) \* D - 1/2. It is always half way
  between two samples, because the number of taps is even. A filter with fewer taps does not change it.

## Loading

Through the [registers](pkt_fir_regs_1_0.md), or `FirFilter.load` in `blocks_1_0.py`:

1. Write `setup`: set, decimation and shift. From now on packets cannot use the set.
2. Write `coefficient` `g_num_dsps` \* D times, from the outermost coefficient to the middle, each one with the number of the set.
   The second half of the filter is the mirror image of the first one.
3. After the last one the set can be used, and its bit in `status` is set. It is loaded if that bit is set and `refused` has not changed.

No packet ever uses a mixture of two filters:

- A set that a packet is using cannot be changed. The write to `setup` is refused, and so are the coefficients behind it. This starts when the
  settings of the packet go by, before its first sample, and ends with its last result. So the decimation in the header is always the one that
  the samples get. `status` shows the set as in use for the same time.
- A packet that ends with the error flag because of its settings lets go of its set at once, also if the rest of it still comes in.
- A packet for a set that does not have all of its coefficients ends with the error flag.
- A write that is refused ends the loading. So does a coefficient for another set, for example of a second program.

## Number formats

| What | Bits |
| --- | --- |
| Samples | 26, so that the sum of two has the 27 bits of the DSP |
| Coefficients | 18, 131072 would be 1 |
| Sum of all products | 45 + log2(16 \* `g_num_dsps`), 54 with 32 DSPs. Nothing is rounded and nothing can overflow |
| Result | 27, one of them above full scale |

The coefficients of a filter with much decimation are small: with 1024 taps the largest one is about 1/16. `shift` gets the lost
bits back: load the coefficients multiplied by 2^shift, and the sum is divided by it. `quantize_fir` in `fir_coefficients_1_0.py`
chooses the shift, and `low_pass` designs a filter.

![Frequency response of the simulated filter](fir.png)

With 18 bits the stop band of these filters ends up at -89 to -96 dB, and at -86 dB in the worst case, /3. What is left comes from
rounding the coefficients, so more taps do not help. With decimation the pass band is 90 % of the output rate. Without it `low_pass`
gives 80 %, and the /1 filter in the plot is a narrower one, with 40 %. The
[down converter](../../../docs/requirements.md#10-the-down-converter) shows the filter at work.

## Timing

![Timing of a short packet](pkt_fir_timing.svg)

- **The input takes one sample per clock**, for every decimation, unless the output has to wait.
- **A result waits for the next one**, or for the end of the packet, because only then it is known whether it is the last one.
  Here y0 is the filter over x2 to x5. It comes out 32 clocks after x7, the end of the next block. With 32 DSPs these are 47 clocks.
- x10 is behind the last whole block, and has no effect.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_block_id` | `natural range 0 to 255` |  | Number of the block in the packet header |
| `g_num_dsps` | `positive range 1 to 256` | `32` | DSPs for I, and as many for Q. Two more are for the output gain |
| `g_num_sets` | `positive range 1 to 8` | `8` | Number of sets |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high, of the packets. The sets stay loaded |
| `i_reset_axil` | in | `std_logic` | The same for the registers. All sets have to be loaded again. Only together with `i_reset`, which can also come alone |
| `i_axil` | in | `t_axil_to_slave` | Registers, AXI4-Lite: from the master |
| `o_axil` | out | `t_axil_from_slave` | Registers: to the master |
| `i_in` | in | `t_stream` | Input stream |
| `o_in_ready` | out | `std_logic` | Its ready |
| `o_out` | out | `t_stream` | The header, then the results |
| `i_out_ready` | in | `std_logic` | Its ready |

## Known issues

- **The filter must be symmetric, with an even number of taps.** Filters with an odd number, like half-band filters, have to be
  designed again with one more or one less. `quantize_fir` fills up shorter filters with zeros at both ends.
- **A shorter filter does not drop fewer results.** The number depends only on `g_num_dsps`.
- **Only the set of the running packet is protected.** If a set is changed while packets in the queue still need it, they use the new
  one, or fail if it is not complete yet.
- **One program at a time can load sets.** Two that do it at the same time get errors. After a reset with `i_reset_axil` all sets have to be loaded again.
- **The time, sample rate and number of samples in the header** stay those of the input of the route. Software works out those of the
  results, see above.
- **A packet that is too short looks like one with a wrong set:** one empty word with the error flag. Compare its length before sending it.
- **Saturation:** a full scale signal with sharp steps can come out larger than it went in, up to 2.3 times with the filters of `low_pass`.
  Above 2 the core itself saturates, and then an output gain does not help. An input shift of 1 with an output gain of 0.88 is safe for
  every signal with these filters.
- **This block cannot be on only one of the ways of two streams that part and meet again.** The route can hang, see
  [pkt_router](../../pkt_router/docs/pkt_router_1_0.md#streams-that-part-and-meet-again). The Python driver refuses it.

## Size

As part of the routed [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#size), with 32 DSPs each for I and Q:
3,557 LUTs, 8,161 registers, 8 block RAMs and 66 DSPs. 1,976 of the LUTs are the memories of the delay lines. The number of sets does not change the block RAM.

## Test

`python run.py "*pkt_fir*"` compares it with the Python model, bit for bit, for all decimations, while other sets are loaded.
It measures the frequency response and draws the plot above in `vunit_out/fir.png`. The down converter is a test of
[dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#test).
