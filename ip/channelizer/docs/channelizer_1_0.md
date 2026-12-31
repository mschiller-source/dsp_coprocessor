<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# channelizer

Takes one wide stream of samples and gives a few narrow bands of it, one after the other in blocks. It is for the FPGA of a radio, so that
USB only has to carry the bands that somebody wants.

The channels are those of the navigation satellites on L1, for a radio with 61.44 MSPS around 1582.5 MHz:

| Channel | Signals | Center | Decimation | Rate | Samples in a block |
| --- | --- | --- | --- | --- | --- |
| 0 | GPS L1 C/A, Galileo E1, BeiDou B1C | 1575.42 MHz | 4 | 15.36 MSPS | 1920 |
| 1 | BeiDou B1I | 1561.098 MHz | 12 | 5.12 MSPS | 640 |
| 2 | GLONASS L1OF | 1601.71875 MHz | 6 | 10.24 MSPS | 1280 |

**1/4 + 1/12 + 1/6 = 1/2,** so all three together are exactly 30.72 MSPS. For the software of the radio that is an ordinary stream with half
the rate, and USB has half the load. This does not work with 56 MSPS, where the bands would be 1/4 + 1/10 + 1/5 of the rate.

It is not a block of the coprocessor's router: it has no packets, and sits in another FPGA. The samples can come in every clock, or with
any pauses between them if the block has a faster clock than the radio, see [Pauses](#pauses).

## Block diagram

```mermaid
flowchart LR
  in(["i_i, i_q<br/>16 bits, up to one in every clock"]) --> mult0["Multiplier"]
  in --> mult1["Multiplier"]
  in --> mult2["Multiplier"]
  nco0["Oscillator"] --> mult0
  nco1["Oscillator"] --> mult1
  nco2["Oscillator"] --> mult2
  mult0 -- "24 bits" --> fir0["FIR, 256 taps<br/>1 of 4"]
  mult1 -- "24 bits" --> fir1["FIR, 768 taps<br/>1 of 12"]
  mult2 -- "24 bits" --> fir2["FIR, 384 taps<br/>1 of 6"]
  fir0 -- "16 bits" --> ram0[("2 blocks")]
  fir1 -- "16 bits" --> ram1[("2 blocks")]
  fir2 -- "16 bits" --> ram2[("2 blocks")]
  ram0 --> order["One block after<br/>the other"]
  ram1 --> order
  ram2 --> order
  order --> out(["o_i, o_q<br/>one in every g_pace-th clock: 2"])
```

The oscillator is that of the [NCO](../../pkt_nco/docs/pkt_nco_1_0.md), and the filter is the core of the
[FIR](../../pkt_fir/docs/pkt_fir_1_0.md) with its coefficients built in. Each filter has 32 DSPs for I and 32 for Q, which is just
enough for a new sample in every clock.

- **Pass band:** 90 % of the rate of each channel, flat to 0.1 dB. From 55 % of the rate on, everything is at least 88 dB down.
- **Levels:** channels 0 and 2 come out 2 times as large as they went in, and channel 1 4 times, because the noise gets less with the bandwidth.
  So the noise of all channels has nearly the level that the wide stream had, and 8 bits are enough for all of them.

## Time

**All of it runs from the reset on, whether somebody listens or not.** Block m begins with wide sample m \* 7680, that is every 125 µs. `i_run` only
decides if they come out. So after a gap:

- All channels are still in step.
- The gap is a whole number of blocks, unless the stream ended within one.
- The phases of the oscillators have gone on, as if nothing had been lost.

**Sample n of a channel in block m belongs to the wide sample m \* 7680 + n \* decimation - 0.5.** Wide sample 0 is the first one after the
reset. The first block that comes out is block 1. The first samples of all channels in a block have the same time, although their filters have different lengths. That
comes from the shape of the filters: with N DSPs result N - 1 belongs to the wide sample -0.5, whatever the decimation, and blocks begin with it.

**With a sample in every clock the delay is always the same:** the first sample of a block comes out 8124 clocks after the first wide sample of this block
went in, 132 µs. That is one block, the filter with 768 taps, and 60 clocks of registers. `Channelizer.delay` in Python has it for other channels.

![The beginning of a block](channelizer_timing.svg)

- **`i_run` may change at any time.** Samples come from the next block on. When it goes low they stop at once, within the block.
- **`i_ready` can stay without a connection** if whoever takes the samples is fast enough. With a sample in every clock at the input there is no
  time to wait: then only `i_run` helps, which leaves out blocks.

## Pauses

This is for a clock that is faster than the samples, for example 200 MHz with 61.44 MSPS: 3 or 4 clocks for each sample. Without connections to
`i_valid`, `i_change` and `i_ready`, and with the default of `g_pace`, there is a sample in every clock and nothing of this chapter matters.

- **Pauses change when the samples come out, but not what they are.** Every sample at the input has `i_valid`, and all blocks, frequencies and times count
  these samples and not the clocks.
- **The first sample of block m comes 61 clocks after wide sample (m + 1) \* 7680 + 383,** if `i_ready` is high. That one is 384 samples behind the block: 372 for the
  longest filter, and 12 because each result waits in the filter until the next one is there. So when the samples stop, a block that needs
  more of them waits, and goes on with them.
- **`g_pace` is the number of clocks for each sample at the output.** It can be up to 2 times the clocks for each wide sample: 6 for 200 MHz. A smaller one works
  too: then a block comes out faster, with a pause behind it.
- **`i_fast` makes it 2,** whatever `g_pace` is. That is for a clock that gets pauses itself in some modes, so that it only comes with a sample:
  [clock_correction](../../clock_correction/docs/clock_correction_1_0.md#power-saving) does that to save power. For the channelizer there is a sample in every clock then.

**Reading has to be fast enough.** A buffer has room for two blocks, so a block has to be read before the next one is there, and each sample before that of
the next block but one is written in its place. The calculation, which `Channelizer.spare_clocks` in Python does for any numbers:

| Clock | Wide samples | `g_pace` | Clocks for a block | Clocks for reading it | To spare |
| --- | --- | --- | --- | --- | --- |
| As the samples | One in every clock | 2 | 7680 | 7680 | 1 |
| 200 MHz | 61.44 MSPS | 6 | 25,000 | 23,040 | 1965 |
| 200 MHz | 20 MSPS | 6, or 10 if a FIFO in the radio's clock takes them | 76,800 | 38,400 | 38,409 |
| 200 MHz | 5 MSPS | 6, or 40 if a FIFO in the radio's clock takes them | 307,200 | 153,600 | 153,639 |

- **The clocks to spare are for `i_ready`, and for samples that come in bursts.** A FIFO of 64 samples before the block takes 208 of them at 61.44 MSPS. With
  a slow radio clock the reading only waits for the FIFO behind the block, and half of the time is left.
- **`o_overrun` tells if it was too slow.** It is high for a clock whenever a sample gets lost or written over, at least 3 clocks before the place where this would
  show in the output. The samples after it are not reliable: reset the block.
- **After `i_ready` went low, up to 5 more samples come,** with a `g_pace` of 5 or more only one, or two where a block begins. If a block has
  been read just in time, the first sample of the next one comes in the clock after its last one, whatever `g_pace` is. While `i_run` is low `i_ready` does not matter.

![The reading waits](channelizer_ready_timing.svg)

**New frequencies from an exact sample on:** `i_change` comes with a sample, and from this one on the oscillators use the `i_phase_steps` of the same clock.
The phase does not jump: that of the next sample is the phase of this one plus the new step. While `i_change` is low the port can have anything. Before the
first change those steps are used that were there at the end of the reset. In Python: `Channelizer.model(i, q, changes)`.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_block` | `positive` | `640` | Samples of the slowest channel in a block. A block has 6 times as many: 3840 samples, 15,360 bytes with 16 bits, fit into one packet over USB. At least 64 |
| `g_pace` | `positive` | `c_total_decimation` | Clocks for each sample at the output, see [Pauses](#pauses). The default is 2, for a sample in every clock at the input |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock, as fast as the wide stream's rate or faster |
| `i_reset` | in | `std_logic` | Synchronous reset, active high |
| `i_phase_steps` | in | `std_logic_vector(48*c_channels'length-1 downto 0)` | The steps of the oscillators for each wide sample, 48 bits each, channel 0 in the lowest ones. 2^48 is a full turn: -frequency / rate \* 2^48. Without a connection they are those of the table |
| `i_valid` | in | `std_logic` | There is a wide sample. Without a connection: in every clock |
| `i_change` | in | `std_logic` | With `i_valid`: `i_phase_steps` are used from this sample on. If it has never been low since the FPGA was loaded, or has no connection, the steps are always those at the port, a clock after the sample |
| `i_i` | in | `std_logic_vector(15 downto 0)` | The wide sample: I |
| `i_q` | in | `std_logic_vector(15 downto 0)` | And Q |
| `i_fast` | in | `std_logic` | High: 2 clocks (`c_total_decimation`) for each sample at the output, and not `g_pace`, which has to be larger. Only changes in reset. Low without a connection |
| `i_run` | in | `std_logic` | Samples are wanted, from the next block on |
| `i_ready` | in | `std_logic` | Low: the reading waits. Up to 5 samples still come. Without a connection it never waits |
| `o_valid` | out | `std_logic` | A sample, in every `g_pace`-th clock, or in every 2nd with `i_fast` |
| `o_first` | out | `std_logic` | The first one of a block |
| `o_channel` | out | `std_logic_vector(1 downto 0)` | Which channel the sample belongs to |
| `o_i` | out | `std_logic_vector(15 downto 0)` | The sample: I |
| `o_q` | out | `std_logic_vector(15 downto 0)` | And Q |
| `o_saturated` | out | `std_logic` | The sample was too large, and is the largest that fits |
| `o_overrun` | out | `std_logic` | One clock: samples have been lost, because the reading was too slow or waited too long |

## Registers

`channelizer_registers_1_0` is the channelizer with registers on the bus that the FPGA images of USRPs have for additions: 32 bits to write and
64 to read. The addresses are from `g_base` on, which is 96. With UHD: `poke32(address * 4, value)` and `peek64(address * 8)`.

| Address | Write | Read |
| --- | --- | --- |
| +0 | Bit 0: on | "CHAN", and the major and minor version, 16 bits each |
| +1 | Anything: forgets which channels were saturated | Bit 0: on. Bits 8 to 10: channels 0 to 2 were saturated |
| +2, +4, +6 | The lower 32 bits of the step of channel 0, 1, 2. Nothing happens before the next one | The step of channel 0, 1, 2, 48 bits |
| +3, +5, +7 | Its upper 16 bits. Now all 48 are used | 0 |
| +8 | | Wide samples in a block (7680), and samples in a block (3840), 32 bits each |

**It is off after a reset,** and `o_on` tells the radio to use its own way, up to the full rate. While it is off, the channelizer is in reset: the clock of a
radio stops and jumps when software chooses another rate, and what that does to a counter must not stay. So choose the rate, then switch it on, then
begin the stream. A new "on" is also a new wide sample 0.

## Other channels

`gnss_channelizer()` in [channelizer_1_0.py](../../../dsp_coproc_python/channelizer_1_0.py) has the list. `scripts/generate_channelizer.py` works out the
filters, and writes them with the steps of the oscillators into `pkg_channelizer_1_0.vhd`. The channels together must have a whole part of the
rate, and the largest decimation must be a multiple of the others.

`i_phase_steps` moves the channels while it runs. Their widths and rates are fixed.

## Known issues

- **A disturbance in a channel at a quarter of full scale can be too large** for the 16 bits of channel 1, and at half of full scale for the others.
  The level of the radio should be about -30 dB, which leaves room for that.
- **The phase of a new frequency begins where the old one was.** A change of `i_phase_steps` is not marked in the samples. `channelizer_registers_1_0` does it in the
  middle of a block, at the clock in which software writes it.
- **At the end of a stream samples stay inside:** a block only comes out when 384 samples of the next one are there. Nothing pushes them out.
- **Up to 125 µs pass until the first block** after `i_run`.

## Size

In an XC7K325T-2 (Vivado 2026.1, this block alone, at 61.44 MHz):

| | Used | Part of the FPGA |
| --- | --- | --- |
| DSP48E1 | 213 | 25 % |
| LUTs | 9,956 | 5 %, of which most are the delay lines of the filters |
| Registers | 21,040 | 5 % |
| Block RAMs | 35.5 | 8 % |

It has 9.8 ns to spare of the 16.3 ns of a clock. For a clock of 200 MHz, with `g_pace` = 6 and all of the inputs in use, 0.6 ns of 5 ns are left, with
10,005 LUTs, 21,163 registers and the same number of DSPs and block RAMs.

## Test

`python run.py "*channelizer*"` compares it with the Python model, bit for bit and clock for clock: noise and tones in all channels, the largest samples
that there are, other frequencies, and starts, stops and resets at any time. With pauses:

- Samples at random times, with anything at the inputs between them, and new frequencies at any of them.
- 200 MHz and a radio with 5 to 61.44 MHz, whose clock stops at times, with a FIFO at the output.
- `i_ready` low for exactly as long as the calculation allows, and one clock longer: then exactly one sample is wrong or missing, and `o_overrun` says so.
- `i_fast`, which changes from one reset to the next.
- Resets, also of a single clock: nothing from before them comes out later, not even `o_overrun`.
