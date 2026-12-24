<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_cfar

Processing block with a CFAR detector (constant false alarm rate). It compares the power of each sample with the mean power
of the samples around it, and sends a short record for each one that stands out, instead of the samples.

- Up to 256 averaging cells before the sample under test and 256 after it, and up to 8 guard cells on each side.
- Threshold, smallest magnitude and grouping of neighbouring crossings are in the header of each packet.
- A detection has its sample number, its magnitude and the noise around it in 1/256 dB, and its phase to 0.001 degree.
- Every packet ends with a trailer with the number of detections, also when there are none.

## Block diagram

```mermaid
flowchart LR
  in(["i_in"]) --> shell["pkt_shell<br/>input shift"]
  shell -- "27+27 bits" --> power["cfar_power<br/>I² + Q²"]
  subgraph core ["cfar_core"]
    power --> window["cfar_window<br/>sum of the cells<br/>before and after"]
    window --> threshold["cfar_threshold<br/>levels in dB,<br/>power_db"]
    threshold -- "crossings" --> group["cfar_group<br/>highest of<br/>each group"]
    samples["I and Q<br/>of 512 samples"] --> group
    group --> fifo["FIFO"] --> cordic["cordic_phase"] --> words["Words"]
  end
  shell --> samples
  words -- "64 bits" --> shell
  shell --> out(["o_out"])
```

| Part | What it does |
| --- | --- |
| `cfar_power` | Power of a sample, exact, in 4 DSPs |
| `cfar_window`, `cfar_cells` | Four delay lines in a row give the cells that enter and leave the averaging windows, and one exact running sum has them all |
| `cfar_threshold` | Compares levels in dB, so that no divider is needed |
| `power_db` | 10\*log10 of two numbers per clock: the position of the leading one, and a table for the 11 bits below it |
| `cfar_group` | Keeps the highest crossing of each group |
| `cordic_phase` | Phase of a detection, in 18 steps |

## How it decides

With p the power of a sample, and S the sum of the powers of the N averaging cells that are in the packet:

- **Crossing:** 10\*log10(p) - 10\*log10(S / N) > threshold, p is at least the smallest magnitude, and N at least `fewest_cells`.
- **Averaging cells** are next to the guard cells, on both sides. At the ends of a packet only the cells inside it count.
- **The mean** S / N counts as 0 dB if it is lower. Else each single step of rounding noise between zeros would be a crossing.
- **Threshold:** for a rate of false alarms in white noise it is 10\*log10(alpha), with alpha = N (rate^(-1/N) - 1) and N averaging
  cells in all. `Cfar.alpha_for(false_alarms, cells)` in `blocks_1_0.py` gives alpha. In the test 16 cells gave 0.1007 per
  sample for 0.1 wanted, and 64 cells 0.0099 for 0.01.
- **Smallest magnitude:** set it some dB below the real noise. Then there are no detections where there is only rounding noise. A
  correlator makes such samples at the end, because it fills up its last frame with zeros.

**Grouping.** A strong target is above the threshold in several samples. The crossings of one group give one detection, the highest one
of them, and the first of equal ones.

| Setting | Effect |
| --- | --- |
| `distance` | A group ends when the gap to the next crossing is more than this many samples. 0 sends every crossing |
| `longest` | A group also ends after this many samples. 0 means no limit |
| `chain` = 1 | The gap counts from the latest crossing. This is the default: one detection for each run of crossings |
| `chain` = 0 | The gap counts from the highest crossing of the group so far. Targets closer to each other stay apart, but a pulse that falls slowly gives a detection every `distance` + 1 samples, and a weak target just before a strong one is lost more easily than one behind it |

![Detection of five echoes behind the correlator](../../../docs/detections.png)

## Settings

`cfar_hop` in `blocks_1_0.py` makes these words. A packet with a value that is not possible, or with any other bit of words 1 to 3 set, is refused.

| Word | Bits | Field |
| --- | --- | --- |
| 0 | | [Gain word](../../pkt_shell/docs/pkt_shell_1_0.md#the-gain-word). Only the input shift has an effect |
| 1 | 15:0 | Averaging cells before, 0 to 256 |
| | 31:16 | Averaging cells after, 0 to 256 |
| | 39:32 | Guard cells before, 0 to 8 |
| | 47:40 | Guard cells after, 0 to 8 |
| | 63:48 | Fewest averaging cells for a test, 1 to the sum of both sides |
| 2 | 15:0 | Threshold in 1/256 dB |
| | 31:16 | Smallest magnitude in 1/256 dB, 0 for none |
| 3 | 15:0 | `distance` |
| | 31:16 | `longest` |
| | 32 | `chain` |

## What comes out

The header as it came in, then 16 bytes for each detection in the order of the samples, and 16 bytes at the end. They go to memory as
they are, whatever the format of samples in the header is.

| Word | Bits | Detection | Trailer |
| --- | --- | --- | --- |
| 0 | 47:0 | Sample, 0 is the first one of the packet | Number of detections in this packet |
| | 55:48 | 0 | 0 |
| | 63:56 | 1 | 2 |
| 1 | 15:0 | Magnitude in 1/256 dB | Number of samples in this packet, bits 47:0 |
| | 31:16 | Mean level of the averaging cells in 1/256 dB, at least 0 | |
| | 63:32 | Phase in 2^-32 turns, with a sign. Half a turn can come out on either side, as almost +180 or almost -180 degrees | 63:48 are 0 |

- **0 dB** is an amplitude of 1 in the 27 bits that the detector sees. Full scale is 156.54 dB there. So the level at the input, in dB of
  full scale, is magnitude / 256 - 156.54 + 6.02 \* input shift. The same is true for the smallest magnitude.
- **In C** a detection is `struct { uint64_t sample_and_kind; uint16_t magnitude, noise; int32_t phase; }`, little endian.
- **In Python** `Detections.from_packet` in `detections_1_0.py` gives samples, dB of full scale and degrees. It checks the trailer.
  Look at its `error` too: if a block in front of the detector refuses the packet, there are no detections and the flag is set.
  `DetectionReader` does the same for a long packet, while it is still coming in.
- **When software gets them:** soon after `max_wait` of the DMA channel has passed. The Python driver sets it to 1 ms if it gets no other
  time. After a reset it is 0, and then they come when the buffer is full or the packet ends. See [axi_sgdma](../../axi_sgdma/docs/axi_sgdma_1_0.md#when-software-gets-a-buffer).
- **Time of a detection:** `Detections.seconds()` has it from the first sample of the packet, whatever is in front of the detector on the
  route. `Detections.stream` also has the sample rate at the detector, and the time on the clock of the header, see
  [`Flow`](../../../docs/requirements.md#sample-rate-time-and-frequency-of-the-results).

A packet can end in three ways:

| Behind the header | Meaning |
| --- | --- |
| Detections and a trailer | All samples were tested. The error and saturated flags of earlier blocks are passed on |
| One word that is 0, with the error flag | The settings were refused |
| Nothing, with the error flag | The packet had no samples |

## Number formats

| What | Bits | Largest error |
| --- | --- | --- |
| Samples | 27, a sign and 26 | |
| Power, sum | 54 and 63 | Exact, for any number of samples |
| Levels inside | 1/4096 dB | 0.0014 dB for each logarithm |
| Magnitude in the record | 1/256 dB | 0.0034 dB, less than one step |
| Phase | 22 bits of a turn, in 32 | 0.001 degree, at any amplitude |

The phase is that of the sample after the input shift. A weak sample has a coarse phase of its own, before any calculation: with
an amplitude of 100 steps, 0.3 degree.

## Timing

![Timing of a short packet](pkt_cfar_timing.svg)

- d0 and d1 are the two words of a detection, t0 and t1 those of the trailer.
- **The input takes one sample per clock** as long as there are few detections. Each one takes 2 clocks at the output, so when more than
  every second sample is a detection the input waits. Nothing is ever lost.
- **A detection comes some 70 clocks after the last cell that it needs**, here x11, and when its group has ended. The trailer comes
  after the last sample has been tested, which takes as many clocks more as there are cells after it.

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
| `o_out` | out | `t_stream` | The header, then detections and the trailer, all with TUSER(0): they are not samples |
| `i_out_ready` | in | `std_logic` | Its ready |

## Known issues

- **False alarms are only right for white noise and full windows.** Behind a filter or a correlator with a window neighbouring samples
  are similar, and there are more. Behind a correlator with a Hamming window, for a rate of 1e-4 and a pulse over 0.8 of the
  sample rate: 2 times as many with 32 + 32 cells, and 5 times with 8 + 8. For a pulse over 0.4 of it: 3 to 5 times and 7 to 20 times,
  for 2 and 8 guard cells. The first and last samples of a packet have fewer averaging cells, with the same effect: for 1e-6 with 16 + 16
  cells and 2 + 2 guard cells the 36 samples at both ends give as many as 133 samples in the middle.
- **Very weak noise is not like noise any more.** Its amplitude should be 4 steps or more, which is a mean level of 12 dB. Below that
  the rate of false alarms is not what the threshold was set for. This also counts for steps from before: 16 bit samples in memory
  have steps of 2048 here.
- **Strong targets hide weaker ones in their averaging cells.** Two equal targets hide each other with fewer than 20 cells at a false alarm rate
  of 1e-6. Use more cells, or put them on one side only.
- **Wide pulses hide themselves:** a pulse has to be narrower than the guard cells and the cell under test together, or only a little
  wider.
- **Frames of an FFT are one long row of samples for it.** The averaging cells and groups near the edge of a frame reach into
  the next one.
- **A DMA buffer can end in the middle of a record.** Software that reads buffer by buffer has to join the two halves, as `DetectionReader`
  does.
- **Only a DMA channel can follow it.** Other blocks take the records for a header, and end the packet with the error flag.

## Size

As part of the routed [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#size):
2,577 LUTs, 4,162 registers, 4.5 block RAMs and 4 DSPs. The shell is a quarter of
the LUTs, and another quarter is the CORDIC.

## Test

`python run.py "*pkt_cfar*" "*power_db*" "*cordic_phase*"` compares it with the Python model, bit for bit, and that model with exact levels and
phases. The test `detected_echoes` of [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#test) puts it behind the full-size
correlator, and draws the plot above in `vunit_out/detections.png`.
