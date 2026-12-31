<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# clock_correction

For the FPGA of a radio: the [channelizer](../../channelizer/docs/channelizer_1_0.md), with a correction for an oscillator that is a bit too fast or too slow. Such a
radio listens beside the right frequency, and takes too many or too few samples in a second. At -0.73 ppm and 1582.5 MHz these are 1155 Hz, and 45 of 61,440,000 samples.

- **The rate:** the [resampler](../../pkt_resampler/docs/pkt_resampler_1_0.md) moves the samples to where a right oscillator would have taken them.
- **The frequency:** the oscillators of the channelizer get the error into their steps. That needs no hardware of its own.

Software finds out how wrong the oscillator is, and writes the steps. The block takes the place of `channelizer_registers`. **After a reset the correction is off,** and what comes
out is bit for bit the same as from there, with the same times.

**Power saving is off after a reset, too.** Then the block draws the same power as one that cannot save any. Software can switch it on, see [Power saving](#power-saving).

## Block diagram

```mermaid
flowchart LR
  subgraph radio1["i_radio_clk"]
    in(["i_sample"]) --> n["N counts"]
    bus(["Registers"])
  end
  subgraph dsp["i_dsp_clk, 200 MHz"]
    resampler["Resampler"] --> choose["Correction<br/>on or off"]
    choose --> channelizer["Channelizer"]
    t["T counts"]
  end
  subgraph radio2["i_radio_clk"]
    count["Blocks are<br/>counted: S"] --> out(["o_sample, o_time"])
  end
  n -- "FIFO, 64" --> resampler
  n -- "FIFO, 64" --> choose
  channelizer -- "FIFO, 64" --> count
  bus -- "sync_handshake" --> dsp
```

The corrected samples need a clock of their own, as there can be more of them than the radio has clocks. The three channels together have half the rate, so they fit back
into the clock of the radio.

| Entity | What it does |
| --- | --- |
| `clock_correction_1_0` | The top: FIFOs, crossings, N, and the time of the samples that come out |
| `clock_correction_registers_1_0` | Registers, starts of the path, changes of the steps |
| `clock_correction_path_1_0` | Resampler and channelizer, and when they have a clock |
| `clock_correction_times_1_0` | T, the edges of the PPS, SNAPSHOT |

## Power saving

At 200 MHz a sample comes in every 3.25 clocks, so most of the block has nothing to do most of the time, and still draws power. So the resampler and the channelizer
have clocks of their own: that of 200 MHz, each through a BUFGCE in this block. With power saving, bit 1 of register 112, these two only have the edges that are needed.

| Clock | Its edges without power saving | Its edges with power saving | What has it |
| --- | --- | --- | --- |
| `dsp_clk` | All: 200 million in a second | All | T, the PPS, the crossings, S, and what decides on the other two |
| `resampler_clk` | All, also without the correction, and while the channelizer is off | 2 for each raw sample: 122.88 million at 61.44 MHz. None without the correction, or while the channelizer is off | Resampler |
| `channelizer_clk` | All, also while the channelizer is off | One for each sample that goes into the channelizer: 61.44 million. None while it is off | Channelizer, and the side of the second FIFO that is written |

- **After a reset it is off,** and it only comes on when software asks for it. There are two reasons not to save:
  - **The load is what it always was.** On some boards the core voltage of the FPGA goes up when it draws less.
  - **The clocks have no pattern.** The pauses repeat every 3.125 µs, and so does the power that the FPGA draws. That could make weak lines at multiples of 0.32 MHz in the spectrum of a radio on
    the same board. On a B210 with a Kintex-7 there were none, but [other weak lines](../../../software/usrp_source/README.md#power-saving-on-a-real-radio) came and went with
    power saving. The samples have this pattern in both cases.
- **The samples are the same with it and without it,** with the same N, S and T. Only the clock in which a sample comes out differs. With power saving it is later:
  in the simulations 42 to 721 clocks of the radio (0.7 to 12 µs) at 61.44 MHz, and up to half a block with a slow radio.
- **Is it there?** Bit 9 of the status says so. It is 0 with `g_power_saving = false`, and in version 1.0. A refused write alone does not say it, as `i_run` can be the reason too.
- **It only changes together with a start of the path,** or while the channelizer is off, and never while `i_run` is high. A reset switches it off at once.
- **`o_power_saving`** is for the rest of the radio: what else it can save, it can switch with the same bit. It comes from a register of `i_radio_clk`.
- **All three clocks have their edges at the same time.** For Vivado they are one clock, and what goes from one to the other is checked with 5 ns.
- **The enable of a BUFGCE has to be in time,** as a late one could cut a pulse. It comes from a register of `dsp_clk`, through one LUT. The register starts behind the clock network and the buffer
  sits before it, so the way has about 2 ns less than a clock. Vivado checks it. That is the same when power saving comes or goes, so there is never a part of a pulse.
- **Where that is too fast, `g_power_saving = false`** leaves it out: one clock for all, and no buffers. Then a write of bit 1 is refused.

With power saving there are also these details:

- **In a reset of the path** both clocks have 16 edges at its beginning, and 8 behind its end, before the first sample. So everything sees the reset, also if its clock has stood still before.
- **For the channelizer it is as if a sample came in every clock,** so it has the [pace](../../channelizer/docs/channelizer_1_0.md#pauses) for that: 2 of its clocks for each sample that it
  sends, 32.6 ns. Without power saving it takes 6 clocks, 30 ns.
- **Why do the samples come later?** What is on its way in the two filters waits for the next samples. And the samples of a block come as fast as those at the input, while without power
  saving they come a bit faster, with a pause behind the block.
- **It has more clocks to spare:** more than a third. Without power saving it is 8 %, 1964 in each block of 125 µs. That only matters if something stops `i_dsp_clk` while samples come.

### Off is as in version 1.0

A simulation counted how often each signal changes, in version 1.0 and in this one without power saving, with the same noise at the input. The states were: never switched on, on without and
with the correction, on with nobody taking samples, off after each of these, off with the correction on, and off after a reset.

- **Every clock had the same edges in each state.**
- **Without the correction 42,259 of the 42,261 signals that both have changed exactly as often.** The other two are the inputs of the resampler, see below. With the channelizer off all did, or all
  but four.
- **With the correction** the samples can come a clock later. That moves single changes over the end of what was counted: the sum of all changes differs by less than 0.01 %.
- **The block RAMs are read as often as before.** That needed a change: the 10 with the blocks of the channelizer are only read for a sample that goes out. In version 1.0 Vivado has found that enable
  by itself, so what was counted for it has it, too. With three clocks Vivado does not find it. Now it is in the VHDL of the channelizer.

What is different:

| | Version 1.0 | Now, without power saving |
| --- | --- | --- |
| Clock buffers for the 200 MHz | One, outside of the block | Three in the block, each for its part of the registers |
| A register for the raw sample, before the resampler | | 34 bits. It only changes with the correction on |
| The raw samples without the correction | They move at 32 inputs of the resampler, whose registers do not take them | They move at the 32 inputs of that register, which does not take them |
| The register before the channelizer, 32 bits | Vivado has it in the shift registers behind it | Registers of its own, as they have another clock |
| S at a SNAPSHOT, with the correction on | | Can be one lower, as that register makes the corrected samples one clock of 200 MHz later. N, T, and the samples with their times are the same |
| Counters for the resets, the enables, and the new bit | | 17 registers. They stand still behind a start |
| Output registers of 4 of the 10 block RAMs, while the channelizer is off | Vivado has switched them off | They have clocks, but nothing to take |

In the netlists for the XC7K325T the resampler and the channelizer have the same DSPs, block RAMs, shift registers, distributed RAMs and registers as in version 1.0, with the same kinds of enables. Only the LUTs differ by a few.

## The three counters

| | Counts | Begins at 0 |
| --- | --- | --- |
| **N** | Raw samples | With each start of the path |
| **S** | Samples that go into the channelizer: the corrected ones, or the raw ones if the correction is off | With each start of the path |
| **T** | 40 MHz of the radio's oscillator: every 5th clock of `i_dsp_clk` | When the FPGA is loaded, and never again. It stands still when `i_dsp_clk` does. If a radio stops that clock whenever a program opens it, values of T can only be compared within one run |

**Corrected sample S is where raw sample P0 + (S - S0) \* step would be.** S0, P0 and the step are in registers, and change with each APPLY. Nothing is rounded in it, so
software can calculate the raw position of each sample to the last of 56 bits behind the point.

## Time of the samples

`o_time` belongs to the sample in the same clock. It is for the header of a packet that begins with it. For sample `place` (0 to 3839) of block `m`:

| Correction | `o_time` |
| --- | --- |
| On | m \* 7680 + 2 \* place. This is S |
| Off | m \* 7680 + 2 \* place + i_time - N + 8124. This is what `i_time` was when the sample came out of `channelizer_registers`, so programs see no difference |

- **The first block after a start is block 1.** Block 0 has no beginning, see the [channelizer](../../channelizer/docs/channelizer_1_0.md#time).
- **If samples get lost behind this block, `o_time` shows how many.** The path goes on whether `i_run` is high or not.
- **If software sets the time of the radio,** `o_time` follows without the correction. With it, S goes on.
- **Nothing depends on the crossings.** The same raw samples, and the same writes at the same ones, give the same bits. The blocks are counted behind the FIFO.

`i_run` can change at any time. Samples come from the next block on. When it goes low they end at once, in the middle of a block too.

## Registers

As on the bus that the FPGA images of USRPs have for additions: 32 bits to write and 64 to read. With UHD: `poke32(address * 4, value)` and `peek64(address * 8)`.

### From `g_channelizer_base` on: 96

Those of `channelizer_registers`. Only the minor version is another one, and it matters more when a step is used.

| Address | Write | Read |
| --- | --- | --- |
| 96 | Bit 0: channelizer on | "CHAN", major version 1, minor version 1 |
| 97 | Anything: forgets which channels were saturated | Bit 0: on. Bits 8 to 10: channels 0 to 2 were saturated |
| 98, 100, 102 | Lower 32 bits of the step of oscillator 0, 1, 2 | What has been written, 48 bits |
| 99, 101, 103 | Its upper 16 bits | 0 |
| 104 | | Wide samples in a block (7680), and samples in a block (3840), 32 bits each |

### From `g_base` on: 112

| Address | Write | Read |
| --- | --- | --- |
| 112 | Bit 0: correction on. Bit 1: [power saving](#power-saving) on. See [below](#starts-and-changes-of-the-steps) | "CLKC", major version 1, minor version 1. In version 1.0 bit 1 has no effect |
| 113 | Step of the resampler, lower 32 bits | Status, see below |
| 114 | Its upper 32 bits | Step in use |
| 115 | Anything: **APPLY** | S0: the first corrected sample with this step |
| 116 | Anything: **SNAPSHOT** | P0: its position among the raw samples, whole ones |
| 117 | Anything: clears bits 2, 4, 5 and 7 of the status | P0: 56 bits behind the point |
| 118 | | S at the last SNAPSHOT |
| 119 | | N at it |
| 120 | | T at it |
| 121 | | N at the last edge of the PPS |
| 122 | | T at it |
| 123 | | Bits 31 to 0: number of edges since the reset. Bits 34 to 32: T goes on so many 5 ns before the edge, 0 to 4 |

**The step of the resampler** is the number of raw samples for each corrected one, with 8 bits for whole ones and 56 behind the point. It has to be within 50 ppm of 1:
2^56 ± 3,602,879,701,896. After a reset it is 0, so somebody has to write one before the correction can be switched on. With the relative error e of the radio's oscillator
(-0.73e-6), the step is 1 + e. The step of the oscillator for a band is -(band - center \* e) / rate \* 2^48, with the distance `band` from the center of the radio.

**Status:**

| Bits | |
| --- | --- |
| 0 | Correction on |
| 1 | An APPLY has not happened yet |
| 2 | A step of the resampler was refused: too far from 1 |
| 3 | Samples were lost in the block, and it gives no more. Until the next start |
| 4 | A result of the resampler was too large |
| 5 | A write of 112 was refused, as `i_run` was high, or as it wanted power saving and bit 9 is 0 |
| 6 | A SNAPSHOT is on its way |
| 7 | An APPLY was refused: the one before it has not happened yet |
| 8 | Power saving is on. This is also what `o_power_saving` says |
| 9 | Power saving is there: `g_power_saving`. 0 in version 1.0 |
| 31 to 16 | Number of starts of the path since the reset, modulo 2^16 |
| 63 to 32 | Number of changes of the step since this start |

## Starts, and changes of the steps

**The path starts** when the channelizer is switched on, and when a write of 112 changes something while the channelizer is on. All of it goes into reset, and N, S and the
blocks begin at 0. That takes about 0.3 µs at 61.44 MHz, and longer if settings are written at the same time. A write of what is there already does nothing.

**Register 112 takes both bits, or none of them.** It refuses a change while `i_run` is high (bit 5 of the status), and one with bit 0 if the step in 113 and 114 is too far from 1 (bit 2). If only
power saving changes and the correction stays on, that is as if the correction was switched on again: the path starts with the steps that were written last, also those that waited for an
APPLY. Software for version 1.0 writes 0 or 1, so it switches power saving off.

**What the path uses** is not always what was written last:

| | Steps of the oscillators | Step of the resampler |
| --- | --- | --- |
| Correction off | From the next block on after the write of the upper half | Not used |
| Switched on, or on and power saving changes | At once, as the path starts | At once. Refused if it is too far from 1 |
| Correction on | Wait for APPLY | Waits for APPLY. Refused if it is too far from 1 |
| Switched off | At once, as the path starts. What was written without an APPLY counts now, too | Not used |

- **All four change at the same corrected sample S0,** the first one of a block. The phase of the oscillators goes on where it was, so the carriers do not jump.
- **The change is in the registers when it has happened.** Then bit 1 goes low, and in the same clock the number of changes, the step, S0 and P0 are the new ones. To read values
  that belong together: read 113, the others, and 113 again.
- **Another start of the channelizer uses the steps of the last APPLY,** also one that was still pending. An APPLY while the channelizer is off counts at once, for its next start.
- **With the correction off** 114 is 1.0, and 115 to 117 are 0. APPLY does nothing.

**Which block is the next one?** That only depends on N at the write. The settings go to the other clock as one word, and raw sample N + 17 gets a mark. They are used

- without the correction: from the first block on that begins with this raw sample or one behind it,
- with the correction: from the first block on whose last sample before it needs this raw sample or one behind it. The resampler needs 18 raw samples behind a position.

Another word can follow 128 samples (2 µs) after the last one. What software writes until then goes with it. `ClockCorrection` in
[clock_correction_1_0.py](../../../dsp_coproc_python/clock_correction_1_0.py) calculates all of this, and what comes out, bit for bit:

```
stream = ClockCorrection().model(i, q, Settings(steps, step), [(n, Settings(other_steps, other_step))])
stream.blocks, stream.numbers, stream.changes
```

## SNAPSHOT and PPS

- **SNAPSHOT** takes N in the clock of the write, and S and T a few clocks later, when it has arrived in the other clock. The three registers change together, and bit 6 goes low. With the
  correction S is behind N by the filters and the crossing: 47 to 49 in the test at 61.44 MHz, and 56 to 58 with power saving. Without it S is about the same as N. If the path stops in the meantime, S and N are 0. A reset ends a SNAPSHOT that is on its way.
- **At an edge of the PPS** T and N are those of the clocks that see it first, each by itself. So each is as exact as its clock: 5 ns, and one raw sample. The delays of the registers against
  metastability are not in them. The three registers change together, about 10 clocks after the edge.
- **N is 0 if the path does not run.** T and the number of edges go on.
- **S has to go up by 61,440,000 from one PPS to the next.** Calculate it from N, with S0, P0 and the step. That checks the correction.

## When something goes wrong

The FIFOs only overflow by a fault, for example if `i_dsp_clk` is too slow. Then the number of a sample would be wrong from there on. So nothing more comes out until the next start, and bit
3 of the status is set. What comes before that is right: the fault travels through the second FIFO together with the samples.

How full they get, of 64, in simulations:

| Clock of the radio | Step | First FIFO | Second FIFO | First FIFO, power saving | Second FIFO, power saving |
| --- | --- | --- | --- | --- | --- |
| 248 ppm above 61.44 MHz (both clocks 100 ppm off are 200) | -50 ppm, then +50 ppm | 10 | 5 | 9 | 8 |
| The same | +50 ppm, then -50 ppm | 10 | 5 | 9 | 8 |
| The same | Correction off | 7 | 5 | 7 | 7 |
| 22 to 33 MHz | -50 ppm, then +50 ppm | 7 | 49 | 7 | 8 |
| 5 MHz | Correction off | 6 | 49 | 6 | 7 |

- **The first one** is empty most of the time: a sample every 3.25 clocks of 200 MHz, and the resampler can take one in every 2nd. What counts here are the ways through the crossing and back, and 8 clocks
  that a sample with a mark waits.
- **The second one** without power saving: it gives a sample in every clock of the radio, and gets one in every 6th of 200 MHz. So it only gets full if the clock of the radio is slower than 33.3 MHz. With 48 in it the
  channelizer waits, and 2 samples can still come.
- **The second one with power saving:** it gets one for every two samples that go into the channelizer. So it stays nearly empty, whatever the clocks are. What is in it is on its way through the crossing.

If the clock of the radio stands still, all waits, and then goes on where it was. It can be slower, down to 5 MHz.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_channelizer_base` | `natural` | `96` | The first of the 9 addresses of the channelizer |
| `g_base` | `natural` | `112` | The first of the 12 addresses of the correction |
| `g_block` | `positive` | `640` | Samples of the slowest channel in a block, see the [channelizer](../../channelizer/docs/channelizer_1_0.md#generics). All numbers here are for 640. At least 64 |
| `g_power_saving` | `boolean` | `true` | `false`: [power saving](#power-saving) is not there. There are no buffers in the block, and nothing else that is for it. For parts and clocks where the enables of the buffers would come too late |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_radio_clk` | in | `std_logic` | Clock of the radio, as fast as its samples: 5 to 61.44 MHz |
| `i_radio_reset` | in | `std_logic` | Synchronous reset, active high. For all but T |
| `i_dsp_clk` | in | `std_logic` | 200 MHz, from the oscillator that is to be corrected, straight from the clock manager: the three buffers are in this block. With `g_power_saving = false` it comes from a buffer outside. No relation to the other clock is necessary. It has no reset of its own |
| `i_dsp_clk_on` | in | `std_logic` | Default `'1'`. Low: all three clocks stop between two pulses. For the time in which the clock manager is in reset. It goes to the enables of the buffers, so it needs a clock that comes from the same clock manager. With `g_power_saving = false` it has to stay high, and the buffer outside needs the enable |
| `i_write` | in | `std_logic` | A write to a register |
| `i_write_address` | in | `std_logic_vector(7 downto 0)` | Its address |
| `i_write_data` | in | `std_logic_vector(31 downto 0)` | And the value |
| `i_read_address` | in | `std_logic_vector(7 downto 0)` | Address to read |
| `o_read_data` | out | `std_logic_vector(63 downto 0)` | Its value, a clock later. 0 for the addresses of others |
| `i_sample` | in | `std_logic_vector(31 downto 0)` | Raw sample, one in every clock. I in the upper half |
| `i_time` | in | `std_logic_vector(63 downto 0)` | Time of the radio: counts its clocks, and software can set it |
| `i_pps` | in | `std_logic` | One pulse per second, asynchronous. The rising edge counts |
| `i_run` | in | `std_logic` | Samples are wanted, from the next block on |
| `o_on` | out | `std_logic` | The channelizer is on: the radio has to take the samples from here |
| `o_power_saving` | out | `std_logic` | Power saving is on, for the rest of the radio. It never changes while `i_run` is high, but in a reset |
| `o_valid` | out | `std_logic` | A sample |
| `o_sample` | out | `std_logic_vector(31 downto 0)` | The sample. I in the upper half |
| `o_time` | out | `std_logic_vector(63 downto 0)` | Its time |

Everything but `i_dsp_clk`, `i_dsp_clk_on` and `i_pps` belongs to `i_radio_clk`.

## Constraints

- **Vivado needs the .xdc files of the crossings,** for every instance (`read_xdc -ref`), behind the file that makes the clocks: `sync_bits_1_0.xdc`,
  [sync_handshake](../../sync_handshake/docs/sync_handshake_1_0.md#constraints)`_1_0.xdc` and `fifo_async_1_0.xdc`. There is none for this block.
- **No `set_false_path` or `set_clock_groups` between the two clocks.** It would switch these limits off without a word.
- **`i_dsp_clk` must never have a pulse that is too short,** not even in a reset. It can change what is in a block RAM, and the coefficients of the filters and the sine
  tables only come with the image: they would stay wrong until the FPGA is loaded again. An MMCM cuts its clock when it goes into reset, and is wild until it is
  locked. So stop the clock before that with `i_dsp_clk_on`, and let it through when the MMCM is locked. With `g_power_saving = false` do that with the buffer outside.
- **`i_pps` goes to one register in each clock.** If there is logic before it that has a clock, it needs a limit of its own.

## Known issues

- **Choose the rate of the radio first, and switch the channelizer on after that.** The clock of a radio stops and jumps when its rate changes.
- **The resampler is good up to 0.386 of the rate:** there its error is at most -80 dB. The channels end at 0.38. Signals beyond that can come out wrong in the places where
  they would fold back.
- **Two edges of the PPS within 0.2 µs can count as one.** While the clock of the radio stands still only the first two count.
- **A SNAPSHOT less than 10 clocks after another one that a reset has ended** can get the T of that one, which is some clocks too old. Software is never that fast.
- **If a pulse is shorter than a clock of the radio,** N can be up to 3 samples off. The number of edges and T are right.
- **Bit 4 of the status comes with the next sample of a block,** up to 0.3 ms after a start.
- **It is made for 200 MHz.** Alone in the part of the KR260 it meets that with +0.42 ns, but not 327 MHz: the enables of two clock buffers come 0.31 and 0.10 ns too late,
  and some paths in the filters 0.09 ns. With `g_power_saving = false` it meets 327 MHz with +0.05 ns.
- **One APPLY at a time:** the next one can only follow when this one has happened, so there is at most one change in a block, 125 µs.

## Size

Alone in an XC7K325T-2, placed and routed with Vivado 2026.1, with the constraints of the crossings:

| | `g_power_saving = true` | `g_power_saving = false` |
| --- | --- | --- |
| DSP48E1 | 254: 213 in the channelizer and 41 in the resampler | The same |
| Block RAMs | 35.5 | 35.5 |
| LUTs | 12,246 of 203,800. 8,682 of them are memory, nearly all in the filters of the channelizer | 12,258 |
| Registers | 29,496 | 29,416 |
| Clock buffers | 3 | 0 |
| `i_dsp_clk`, 5.0 ns, all three clocks | Setup +0.608 ns, hold +0.033 ns. The slowest path is inside the channelizer | Setup +0.647 ns, hold +0.047 ns |
| The enables of the buffers for the resampler and the channelizer | Setup +1.26 ns, hold +1.10 ns | |
| `i_radio_clk`, 16.276 ns | Setup +4.673 ns, hold +0.056 ns | Setup +4.588 ns, hold +0.067 ns |
| Crossings | 773 endpoints in `report_cdc`, all safe and with a limit | The same |

## Test

`python run.py "*clock_correction*"` compares all that comes out with the Python model, bit for bit, with clocks of 5 to 61.44 MHz with jitter, and 200 MHz.
Most tests run three times: without power saving, with it, and with `g_power_saving = false`. In those with random starts it comes and goes at random too:

- Next to `channelizer_registers`, with the same samples: the same bits and the same times.
- New steps, starts and stops, other times and resets, all at random, while the clock of the radio stops now and then.
- Power saving is switched between two streams, at any time, alone or together with the correction, also while the channelizer is on. While a stream runs that is refused.
- It is switched while the channelizer is off, also right behind the end of a stream and right before the next start. Each pulse of the clocks is a whole one, the enables of the buffers only change
  just behind an edge, and each reset has edges.
- 300 starts, with writes in the clocks just before and in them: the path has the last settings before raw sample 0.
- APPLY at the last raw sample that is early enough for a block, and at the next one.
- All registers, and everything that is refused.
- N and T at a PPS and at a SNAPSHOT, against the times of the edges of both clocks. Pulses that are too short for the radio, and pulses while its clock stands still.
- A reset while a SNAPSHOT is on its way, and one that would never get its answer.
- A clock that is too slow, so that samples get lost: no wrong one comes out, and the next start is good again.
- The largest samples.
- The edges of the three clocks are counted, with power saving and without it, with the channelizer, the correction and `i_run` on and off: as many as in the table above. Without power saving all three have
  the same number, from the first edge of the simulation on. `i_dsp_clk_on` stops all of them for up to 0.3 µs, at any time, but not more often than the clocks to spare allow.

`python -m unittest dsp_coproc_python.test_clock_correction_1_0` tests the model. One test gives it the samples of a radio whose oscillator is wrong by 30 ppm: the tones come out as with a right one.
