<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# DSP Coprocessor requirements

Section 2 has the decisions of the project owner. Everything else is the design that follows from them, as it has been built.

## 1. Purpose

Speed up software defined radio functions in the FPGA fabric of a Xilinx KRIA KR260
(Zynq UltraScale+, `xck26-sfvc784-2LV-c`). All data starts and ends in software on the ARM
processor; there is no ADC. The first application is a frequency domain correlator.

## 2. Decided

| # | Topic | Decision |
| --- | --- | --- |
| D1 | First application | Correlator: DMA → FFT → coefficient memory → complex multiplier → IFFT → DMA |
| D2 | Rate | One complex sample per clock, with 450 MHz for the router and the processing blocks. The DMA has a clock of its own, 327 MHz: the ports of the processor take no more than 333 MHz |
| D3 | Control | Data moves in packets. A header carries capture time, capture frequency, antenna element or beam number, the list of blocks to go through, and the settings of each block. Stored coefficients are the exception and are loaded separately |
| D4 | Route length | Up to 16 blocks in a row before the data returns to software |
| D5 | Sample width | 32-bit I and 32-bit Q through the router. Blocks may use fewer bits inside, with gain control to match |
| D6 | FFT size | 8K FFT and 8K IFFT, fully pipelined if it fits |
| D7 | Packet length | Long. A packet ends when the settings have to change |
| D8 | Time and frequency | Encoded as in VITA 49.2. The packet itself is our own format |
| D9 | CFAR output | Detections go to software through a DMA channel |
| D10 | Software | Python in Linux user space first, a kernel driver later. What has to be done for each packet is also there in C, for programs with many packets a second |
| D11 | Operating system | Ubuntu 24.04 on the KR260 |
| D12 | Target | Xilinx DSPs, block RAM and UltraRAM. Intel is not a target for now |
| D13 | Licence | BSD only. Anything else is written from scratch |
| D14 | Hardware | On order. Simulation only until it arrives, so no ILA |
| D15 | Languages | VHDL for the FPGA; Python testbenches with VCST, VUnit and cocotb. No Xilinx IP |
| D16 | NCO and coefficients | Blocks with one input and two outputs. The packet flows through them unchanged to the first output. The second output is the generated stream, aligned with it. Usually both go to the two inputs of the next block, such as the multiplier, but each can be routed on its own |
| D17 | Coefficient memory | Holds several sets, their number a generic. The header chooses the set and the block length after which the coefficients repeat. At least 18-bit I and 18-bit Q |
| D18 | Settings | Each block defines its own settings, as many as it needs. No block needs to know about those of another |
| D19 | Start of a packet | Every packet starts fresh. The NCO starts at a phase given in the header. The FIR drops its first results, as many as it has taps divided by the decimation, so that no sample from before the packet is in the output |
| D20 | FIR coefficients | 18 bits, real, symmetric, the same for I and Q. Up to 8 sets, loaded over AXI registers. The decimation belongs to a set, so the header only chooses the set |
| D21 | Reference length | Up to 4096 samples |
| D22 | Packet header | The layout of section 4 |
| D23 | Editor | The repository has the project file of the VHDL LS extension, kept up to date with the library |
| D24 | NCO | 48-bit tuning word and starting phase, programmable phase dither, at least 18-bit I and Q from one quarter-sine table in a dual-port RAM. SFDR of at least 80 dB, preferably more than 100 dB |
| D25 | Documents | Every block has one in its `docs` folder, with a description, a block diagram, inputs and outputs, and known issues. A timing diagram where the timing is tricky |
| D26 | FIR size | Decimation by 1 to 16. A generic sets the number of DSPs, by default 32 for I and 32 for Q. With their pre-adders these are 64 taps without decimation, and that many more for each step of it: 1024 at 16 |
| D27 | FIR gain | I and Q have a gain each |
| D28 | Samples in memory | 16+16, 18+18, 24+24 or 32+32 bits, the middle two packed without unused bits. Each packet chooses, for each direction. Detections are not samples and keep their 64 bits |
| D29 | CFAR | Compares the power of a sample with the mean of up to 256 averaging cells before and 256 after it, behind up to 8 guard cells on each side. The header sets these numbers, the threshold, a smallest magnitude, and how neighbouring crossings are grouped into one detection. A detection is 16 bytes: sample number, magnitude and noise in 1/256 dB, phase to 0.001 degree. A trailer with their number ends every packet |
| D30 | Data that comes rarely | A DMA channel to software hands over what it has when the oldest of it has waited for a time that software sets. The Python driver sets 1 ms by default. So detections do not wait for the end of a long packet |
| D31 | Resampler | Any ratio of sample rates, for example from 30.72 to 20.46 MSPS, with a Farrow filter. It lowers the rate, or raises it to at most twice as much, and a ratio close to 1 corrects an oscillator. The FIR in front gets close to the output rate and takes away what would alias |
| D32 | Two multipliers | A down converter and a correlator each need a complex multiplier. With two of them both fit on one route, or run at the same time on two routes, if each has a DMA channel to software of its own |
| D33 | Blocks that write into the header | A block that gets a part of its settings from AXI registers writes what it had into its own settings in the header, as the packet goes by. So the header that comes back says how the results were made. The FIR does this with its decimation. What no block knows, such as the length of a correlator's reference, software puts there |
| D34 | Tracking of navigation satellites | One block follows up to 4 satellites in the same packet of samples, with 8 correlators each. It only makes the sums. The loops are in software, which gets the sums two packets later and allows for that. It turns each sum to where the carrier turned out to be, so late sums and long packets cost nothing. Codes, subcarriers and how long a record is come from software, so the block knows no system. Each packet starts fresh, as in D19, and ends with the rest of each satellite's sums, so its length does not have to fit the codes |
| D35 | Narrow bands from the radio | A radio with a large enough FPGA makes the narrow bands itself, with the [channelizer](../ip/channelizer/docs/channelizer_1_0.md), and sends blocks of them in turn. That is half the load for USB, and the coprocessor does not have to read the wide stream from memory. It is switched on by software. Without it the radio sends the wide stream, up to its full rate. The frequencies are registers, the widths and rates are fixed when the FPGA is built |

## 3. Overview

```
 DDR ──► DMA in 0 ──►┐                      ┌──► FFT 0 / FFT 1 (each forward or inverse)
 DDR ──► DMA in 1 ──►│                      ├──► complex multiplier (two inputs)
                     │                      ├──► NCO                 ═══► data + sin/cos
                     │   stream router      ├──► coefficient memory  ═══► data + coefficients
                     │  (full crossbar)     ├──► decimating FIR
 DDR ◄── DMA out 0 ◄─┤                      ├──► resampler
                     │                      └──► CFAR
                     └── route controller: reads each header, reserves the blocks, sets the crossbar
```

Every block takes its input from the router and gives its outputs back to it; `═══►` marks the blocks
with two outputs. Some routes:

```
Correlator:      DMA in ─► FFT ─► coefficient ═╤═► multiplier ─► IFFT ─► DMA out
                                  memory       ╘═►
Down converter:  DMA in ─► NCO ═╤═► multiplier ─► decimating FIR ─► DMA out
                                ╘═►
                 the same up to the FIR ─► resampler ─► DMA out
Detector:        the correlator up to its IFFT ─► CFAR ─► DMA out
All in one:      the down converter up to the resampler ─► the detector, with the second multiplier
```

- The number of DMA channels in each direction is a generic: built as 2 in and 1 out, designed for
  up to 8 and 8.
- The blocks of section 8 and the DMA channels come to 13 router inputs and 12 router outputs, counting two
  FFTs, two multipliers with two inputs each, and two outputs each on the NCO and the coefficient memory.
- The DMA works with 327 MHz, and the router and the processing blocks with 450 MHz. Samples cross between the two clocks inside
  the DMA, as beats of 128 bits, so a flow has a sample in every clock of the faster one. See [Two clocks](../ip/dsp_coproc/docs/dsp_coproc_1_0.md#two-clocks).
- A 16 x 16 crossbar with 64-bit data was built as a trial for this device: 6,455 LUTs (5.5 %),
  meeting 300 MHz after routing, on its own. A full crossbar is affordable.

## 4. Packet

A packet is a header, then samples, and ends with TLAST. In memory it is one block of data, little
endian, that may be spread over many DMA descriptors.

The header has three parts, in 64-bit words:

1. **Common**, 8 words, the same for every packet.
2. **Hops**, one word for each block on the route: which block, where its outputs go, and a pointer to
   its settings.
3. **Settings**, for each block as many words as that block defines.

The hop word has no settings in it, only where they start and how many there are. The header grows with
what the blocks on the route need, up to 65,535 words in all. For example, a route through an NCO with
5 words of settings, a block with 8, and a DMA output with none has a header of 24 words:

| Word | Content |
| --- | --- |
| 0 to 7 | Common |
| 8 | Hop 0: NCO, settings start at word 11, 5 words |
| 9 | Hop 1: the block with 8, settings start at word 16, 8 words |
| 10 | Hop 2: DMA output, no settings |
| 11 to 15 | The 5 settings of the NCO |
| 16 to 23 | The 8 settings of the other block |
| 24 on | Samples |

The fields in detail:

| Common word | Bits | Field |
| --- | --- | --- |
| 0 | 15:0 | Magic number `0xD5C0` |
| | 23:16 | Header version, 1 |
| | 31:24 | Number of hops, 1 to 16 |
| | 47:32 | Length of the whole header in words |
| | 49:48 | Samples in memory, from software: 0 is 16+16 bits, 1 is 32+32, 2 is 18+18 packed, 3 is 24+24 packed |
| | 51:50 | TSI, VITA 49.2 code: none, UTC, GPS, other |
| | 53:52 | TSF, VITA 49.2 code: none, sample count, picoseconds, free running |
| | 55:54 | Samples in memory, to software: the same codes |
| | 59:56 | Entry: the hop the packet goes to first, normally 0 |
| | 60 | Entry: 1 is the second input of that hop |
| | 61 | Source is 0 an antenna element, 1 a beam |
| 1 | 31:0 | Tag for software, passed through |
| | 63:32 | Capture time of the first sample, integer seconds |
| 2 | 63:0 | Capture time, fraction |
| 3 | 63:0 | Capture frequency, signed, 2^-20 Hz |
| 4 | 63:0 | Sample rate at the input of the route, 2^-20 Hz |
| 5 | 63:0 | Number of samples at the input of the route, 0 if not given |
| 6 | 15:0 | Antenna element or beam number |
| 7 | | Reserved, 0 |

| Hop bits | Field |
| --- | --- |
| 7:0 | Block number |
| 13:8 | Where the first output goes: hop (11:8), second input (12), connected (13) |
| 21:16 | Where the second output goes, in the same way |
| 47:32 | Settings: the word of the header where they start |
| 63:48 | Settings: number of words, 0 for none |

A block with gain control puts this word first in its settings:

| Gain bits | Field |
| --- | --- |
| 7:0 | Input shift: right, or left if negative |
| 15:8 | Input shift of the second input |
| 23:16 | Output shift |
| 49:32 | Output gain, signed 18 bits, 65536 is 1.0 |

- A block is on a route at most once (section 6), so it finds its hop by its own block number and its
  settings by the pointer there. `ip/pkt_settings` does this for every block, as the header goes by and
  without delaying it. A block does not run if the number of words is not what it expects, which
  catches software and hardware that do not match.
- Every block passes the header on, on both outputs if it has two. Software gets it back in front of the
  results as it sent it, but for one thing: a block can write into its own settings. It does so if a part of
  what it works with comes from AXI registers. The FIR writes the decimation of its coefficient set.
- A block cannot change the common words, such as the sample rate. They have left before it has read its own
  settings. Software works out the rate and the times of the results from the settings, see below.
- The other way considered was that each block removes its settings from the front of the packet. That
  needs one fixed order of blocks, which a route with two outputs does not have, and software would not
  get the header back.
- Outputs only go to later hops, and an input gets one stream. The Python code checks this before a
  packet is sent.
- A block with two inputs passes on the header of the first. The one of the second must have the same
  tag; it is then dropped.
- A header with a wrong magic number, version, hop count or block number is not processed: the packet
  is read to its end, dropped and reported.
- Saturation and errors are only known at the end of a packet. They travel in TUSER with TLAST, and
  the DMA writes them into the descriptor.

The definition is in `ip/pkg_dsp_coproc/hdl/pkg_dsp_coproc_1_0.vhd` for VHDL and
`dsp_coproc_python/packet_1_0.py` for Python. A test checks that they agree.

### Sample rate, time and frequency of the results

The common words are those of the samples that went in. `Flow` in `dsp_coproc_python/flow_1_0.py` works out those of the results, from
the header alone:

```python
stream = Flow(received.header).output
stream.sample_rate       # Hz
stream.first_time        # seconds from the first sample of the packet to the time that the first result belongs to
stream.seconds(numbers)  # the same for any results
stream.timestamp(number) # seconds and picoseconds, on the clock of the header
stream.center_frequency  # what is at 0 Hz in the results
stream.count             # how many there are, if the header has the number of samples
```

Sample n of a stream belongs to the position first + n \* step, in samples at the input of the route. The packet starts with first = 0 and
step = 1, and each block on the route changes them:

| Block | first | step |
| --- | --- | --- |
| FIR, decimation D | + ((DSPs + 1) \* D - 1/2) \* step | \* D |
| Resampler | + (17 + start) \* step | \* its step |
| FFT, coefficients, multiplier and inverse FFT, as a correlator | + (first output - overlap - delay of the reference) \* step | |
| NCO, multiplier, CFAR detector | | |

- **The output sample rate** is that of the header divided by step.
- **The time is that of the signal**, without the delay of the filters. Behind a correlator it is the start of the echo. A sample number in a
  detection counts the samples at the input of the detector, so its time is that of this sample.
- **The numbers are exact** until the end, as fractions. At 15.36 MSPS decimated by 3 and resampled by 1280 / 1023 the rate is
  4.092 MSPS, and the first result belongs to 149.5 samples behind the start of the packet, 9.73 µs.
- **An FFT without an inverse one** gives frames. Then there are the times of the frames, and the frequency of each value.
- An oscillator moves the center frequency. With a chirp there is none.
- **Two packets that meet in a multiplier** must belong to the same times. The header that comes back is the one from the first input, and
  `Flow` takes the times from it. It cannot check those of the other packet, and there is no center frequency.

In the simulated design a tone goes through random routes, and comes out with the phase that these times give it, to 1/1000 of a sample.

## 5. Streams between blocks

AXI-Stream with 64-bit TDATA (I in 31:0, Q in 63:32), TLAST, and 3 bits of TUSER: not a sample,
saturated, error. Words that are not samples are those of the header, and results of another kind,
such as the detections of the CFAR. No TKEEP, TSTRB, TID or TDEST. Every block honours TREADY at all
times. With no ADC, stalling loses nothing.

Between blocks a sample always has 32+32 bits. Only in memory there are four formats, one for the
samples from software and one for those to software, in the header of each packet:

| Format | Bytes per sample | At 450 MSPS | |
| --- | --- | --- | --- |
| 16+16 bits | 4 | 1.8 GB/s | The usual one for samples from an ADC |
| 18+18 bits, packed | 4.5 | 2.0 GB/s | A little more memory for 12 dB less rounding noise |
| 24+24 bits, packed | 6 | 2.7 GB/s | Results as accurate as with 32+32 bits |
| 32+32 bits | 8 | 3.6 GB/s | Nothing to convert for software |

Packed means that there are no unused bits between samples. The end of the packet is filled up to 4
bytes with 0. In every format full scale is full scale of the stream. The DMA rounds on the way to
memory. `samples_1_0.py` converts for software. Words that are not samples go to memory with all of
their 64 bits, in every format.

## 6. Routes

A long packet occupies every block on its route at once. This has three consequences:

1. **A route cannot use the same block twice.** The front of the packet would wait for a block that
   the rest of the same packet still occupies. The correlator therefore has two FFT instances, and there
   is a second multiplier for a down converter in front of it.
2. **Two packets that share blocks in a different order can block each other forever.** The route
   controller prevents this: it reads the header and starts a packet only when *all* blocks on its
   route are free, then reserves them together. Each is released when the packet's TLAST leaves it.
3. **Two outputs that part must not meet again behind different delays.** If one output of the NCO goes
   to the multiplier directly and the other through an FFT, the multiplier waits for the FFT, the direct
   path fills up, the NCO stops, and the FFT never gets the rest of its frame. Only a [reset](../ip/axi_sgdma/docs/axi_sgdma_1_0.md#reset-by-software) ends this, which software can give. Both
   outputs going straight to the same block is always safe, and so is each going somewhere that never meets
   the other. The Python driver refuses the routes that can hang, before anything is sent. The hardware does not.
   The [router](../ip/pkt_router/docs/pkt_router_1_0.md#streams-that-part-and-meet-again) has the exact rule.

Packets with no block in common run at the same time. Software can abort one route without disturbing
the others.

Two packets from software can also meet in one block, one on each input. Both then have the same tag and
the same list of hops, each with its own entry, and they start only when both are there.

How the route controller does this, how long it takes and why it drops a packet is in the document of
[pkt_router](../ip/pkt_router/docs/pkt_router_1_0.md).

## 7. What all blocks share

A common shell, `pkt_shell`, around each block sends the header on, picks out the settings of this
block, handles stalls and flags, and adds gain control. The block inside sees only samples and settings.

- The first settings word of such a block is its [gain word](../ip/pkt_shell/docs/pkt_shell_1_0.md#the-gain-word):
  shifts at the inputs, and gain and shift at the output. All of them round to even and saturate. The FIR
  has a second one, for Q.
- Up to 27-bit data with 18-bit coefficients fits one DSP48E2 per real multiplication, so blocks work
  with 27-bit data and 18-bit coefficients. The FIR adds two samples before it multiplies, and takes 26 bits.
- The first output of a block with two outputs is the input bit for bit: no shift, gain or rounding.
- A packet whose settings for a block are missing, of another length or not allowed is not processed. Its
  header goes on, followed by one empty word with the error flag, so software hears about it.
- Two inputs of different length are cut to the shorter one, with the error flag.

## 8. Blocks

The document of each block has its settings, inputs and outputs, timing, known issues and size.

| Block | Needed for | What it has to do |
| --- | --- | --- |
| [axi_sgdma](../ip/axi_sgdma/docs/axi_sgdma_1_0.md) | correlator | Scatter gather DMA with 1 to 8 channels each way, set by generics. One 128-bit AXI master with 40-bit addresses. A stalled channel does not hold up another, and without buffers a packet waits |
| [pkt_router](../ip/pkt_router/docs/pkt_router_1_0.md) | correlator | Router and route controller, sections 3 and 6 |
| [pkt_shell](../ip/pkt_shell/docs/pkt_shell_1_0.md) | correlator | Block shell with gain control, section 7 |
| [pkt_fft](../ip/pkt_fft/docs/pkt_fft_1_0.md) | correlator | 8 to 8192 points, one sample per clock. Size, direction, a shift behind each stage, output order and overlap/save can change with each packet. Two of them, each forward or inverse |
| [pkt_complex_mult](../ip/pkt_complex_mult/docs/pkt_complex_mult_1_0.md) | correlator, down converter | Multiplies two inputs, sample by sample. The second is rounded to 18 bits. Two of them |
| [pkt_coeff_memory](../ip/pkt_coeff_memory/docs/pkt_coeff_memory_1_0.md) | correlator | 4 sets of 8192 coefficients of 18+18 bits (generics). The header chooses the set and the block length after which it repeats. Software cannot write a set that a packet is using |
| [pkt_nco](../ip/pkt_nco/docs/pkt_nco_1_0.md) | down converter | 48-bit phase step and starting phase, programmable dither, 18+18 bits, spurs at least 80 dB down and preferably 100 dB. Every packet starts at the phase in its header |
| [pkt_fir](../ip/pkt_fir/docs/pkt_fir_1_0.md) | down converter | Decimating FIR filter, by 1 to 16, with symmetric 18-bit coefficients. 64 to 1024 taps with 32 DSPs each for I and Q. The header chooses one of up to 8 sets of coefficients |
| [pkt_resampler](../ip/pkt_resampler/docs/pkt_resampler_1_0.md) | down converter | Arbitrary resampler, D31. The header has the ratio, to 2^-56, the position of the first result, and if wanted the exact number of results. Its error is -85 dB up to 1/3 of the input rate, and -77 dB up to 0.4 |
| [pkt_cfar](../ip/pkt_cfar/docs/pkt_cfar_1_0.md) | detector | CFAR detector, D29. Detections go as a packet to a DMA channel |
| [pkt_tracker](../ip/pkt_tracker/docs/pkt_tracker_1_0.md) | [GNSS receiver](gnss_receiver.md) | Correlators for 4 satellites, D34, and a memory for the codes of 128. |

All of them come together in [dsp_coproc](../ip/dsp_coproc/docs/dsp_coproc_1_0.md). The numbers that packet headers use for the blocks, and the
registers, stay where they are when a DMA channel or a block is added:

| Block number | Block | Registers |
| --- | --- | --- |
| 0 to 7 | DMA channels to software, as many as there are | 0x0000 |
| 8 | Coefficient memory | [0x1000](../ip/pkt_coeff_memory/docs/pkt_coeff_memory_regs_1_0.md) |
| 9 | Complex multiplier | none |
| 10, 11 | FFT | none |
| 12 | NCO | none |
| 13 | FIR | [0x2000](../ip/pkt_fir/docs/pkt_fir_regs_1_0.md) |
| 14 | CFAR | none |
| 15 | Resampler | none |
| 16 | Second complex multiplier | none |
| 17 | Correlators for navigation satellites | [0x3000](../ip/pkt_tracker/docs/pkt_tracker_regs_1_0.md) |
| none | [Which bitstream this is](../ip/axil_fpga_version/docs/axil_fpga_version_1_0.md) | [0xF000](../ip/axil_fpga_version/docs/axil_fpga_version_regs_1_0.md) |

## 9. The correlator

With an 8K FFT and a reference of L samples, each FFT frame yields 8192 - L + 1 new samples:

| Reference length | Input rate at 450 MHz |
| --- | --- |
| 1024 | 394 MSPS |
| 2048 | 338 MSPS |
| 4096 | 225 MSPS |

The simulation of the complete design, from memory to memory, with an LFM pulse of 4096 samples over
100 MHz at 125 MSPS:

![Pulse compression in the simulated design](correlator.png)

| | Simulated | In theory |
| --- | --- | --- |
| Largest sidelobe, reference as it is | -13.28 dB | -13.28 dB |
| Largest sidelobe, reference with a Hamming window | -42.69 dB | -42.69 dB |
| Echoes of -10, -15 and -20 dB to the noise come out at (Hamming window) | 25.2, 20.4 and 13.8 dB | 24.8, 19.8 and 14.8 dB |
| Largest error next to double precision, 32 bit samples | -100 dB | |
| The same with 16 bit samples in memory | -83 dB | |
| Highest input rate, at 450 MHz | 225.1 MSPS | 225.0 MSPS |

The echoes differ from the theory because of the noise at the peak itself. All FFT stages shift by one, so
nothing can overflow, and the gain at the end makes up for it. `run.py` draws this plot after the
tests, also in CI. The driver for it is `dsp_coproc_python/correlator_1_0.py`.

With the [CFAR detector](../ip/pkt_cfar/docs/pkt_cfar_1_0.md) at the end of the route only a list of echoes comes back. In the simulation
five echoes, 3 to 20 dB below the noise, give five detections at the right samples, and no false one. These are
312 bytes for 81,940 bytes of samples:

![Echoes found by the simulated design](detections.png)

What exists has been routed for the KR260 part, without the processor, with 327 MHz for the DMA and 450 MHz for everything else
([how](../README.md#building-with-vivado)):

| | LUT | Block RAM | UltraRAM | DSP | Slack |
| --- | --- | --- | --- | --- | --- |
| `dsp_coproc`: the complete coprocessor, 2 + 1 channels from + to software | 42,523 (36 %) | 39.5 | 28 | 317 | 0.006 ns |
| DMA and router alone, 2 + 1 channels, all with 350 MHz | 4,570 (3.9 %) | 6 | | | 0.37 ns |
| DMA and router alone, 8 + 8 channels, the most there can be, all with 350 MHz | 25,116 (21 %) | 32 | | | 0.09 ns |

Vivado stops improving a design once it meets the timing, so the slack goes up and down by some hundredths
of a nanosecond from one version to the next. What misses by that little is repaired after routing. The tightest paths are in other
blocks each time.
The builds count with the jitter of a real clock generator, which takes 0.02 ns. The chip itself allows 500 MHz: that is the limit of
its UltraRAMs in this speed grade.

The blocks of the complete coprocessor:

| | LUT | Block RAM | UltraRAM | DSP |
| --- | --- | --- | --- | --- |
| DMA | 3,729 | 6 | | |
| Router, with all blocks connected | 5,129 | | | |
| Coefficient memory | 958 | | 4 | 2 |
| Complex multiplier, each of the two | 1,308 | | | 6 |
| FFT of up to 8192 points, each of the two | 6,418 | 9 | 10 | 26 |
| NCO | 1,282 | 0.5 | | 5 |
| FIR, 32 DSPs each for I and Q | 3,553 | 8 | | 66 |
| CFAR detector | 2,751 | 4.5 | | 4 |
| Resampler | 2,204 | | | 84 |
| Which bitstream this is | 4 | 0.5 | | |

The part has 144 block RAMs, 64 UltraRAMs and 1,248 DSPs. Both FFTs are fully pipelined; there is
no need for a smaller batch design.

Memory bandwidth: a stream is 1.8 GB/s with 16+16 bit samples and 3.6 GB/s with 32+32, see section 5. One
128-bit port carries at most 5.2 GB/s in each direction at 327 MHz, and the DDR peaks at 19.2 GB/s. Two inputs
at full rate need 7.2 GB/s with 32+32 bits and 5.4 GB/s with packed 24+24 bits, more than one port has. Packed 18+18 bits
(4.1 GB/s) and 16+16 bits (3.6 GB/s) leave room for the headers and for pauses of the memory.

## 10. The down converter

NCO, multiplier and FIR move a band to 0 and lower its sample rate, at one input sample per clock. In the simulation of the complete
design, from memory to memory, two weak tones are next to two strong ones, and the FIR decimates by 16 with 1024 taps:

![The down converter in the simulated design](down_converter.png)

| | Simulated |
| --- | --- |
| Tones of -80 and -90 dB in the band | -80.01 and -90.04 dB |
| Tones of -8 dB outside, where they fold into the band | -114.7 and -109.4 dB |
| All that is left without the two wanted tones | -102 dB |

A long signal in packets that overlap by the number of taps gives the same output as one long packet, bit for
bit. With dither in the NCO only its noise differs, because the random numbers start again in each packet. The
driver for it is `dsp_coproc_python/down_converter_1_0.py`.

With an output rate that is not a whole fraction of the input rate the [resampler](../ip/pkt_resampler/docs/pkt_resampler_1_0.md) goes
behind the FIR. In the simulation of the complete design the FIR decimates 122.88 MSPS by 4 to 30.72, and the resampler makes 20.46 MSPS
from that. Next to three tones of -12, -40 and -70 dB in the band there are two strong ones outside. Without the FIR both would
alias into the band, one of them already when it decimates. Without the three wanted tones, at their exact places in time, -102 dB of full scale are left.

### Down converter and correlator on one route: GPS satellites

This test uses a [recording](../test_data/README.md) of GPS L1 at 15.36 MSPS. It is no GPS receiver. It shows that the C/A code of a certain
satellite is in the recording, with every block of the design on one route:

```mermaid
flowchart LR
  a["DMA<br/>15.36 MSPS"] --> b["NCO,<br/>multiplier 9"] --> c["FIR<br/>decimates by 3<br/>5.12 MSPS"] --> d["Resampler<br/>4.092 MSPS"]
  d --> e["FFT"] --> f["Coefficients,<br/>multiplier 16"] --> g["Inverse<br/>FFT"] --> h["CFAR"] --> i["DMA"]
```

- The NCO takes out the carrier offset of the satellite, which has to be known to about 250 Hz.
- 4.092 MSPS are 4 samples for each chip of the code. The reference of the correlator is one period of the code: 1023 chips, 4092 samples,
  1 ms.
- So there is a detection every millisecond. The bits of the satellite's data take 20 ms each. Where a bit has another sign than the one
  before, the phase of the detections turns by 180 degrees.
- For another satellite the same samples go through the same route again. Only the header changes, with another carrier and another
  coefficient set.

The satellites are 14 to 17 dB above the noise after one period of the code. The simulated design finds PRN 12, 32, 11 and 31 in 5 ms of the
recording, and nothing for PRN 3, which is not in it. Each run is bit for bit as in the Python model. The code for it is in
`dsp_coproc_python/gps_1_0.py`.

The test `gps_one_second` sends the whole second through the simulated design. It takes about five hours, so it only runs with `run.py --long`.
It finds all 1000 periods of PRN 12, on average 17.4 dB above the noise. Its data changes sign 23 times, always a multiple of 20 periods
apart. In 50 ms of the recording it also finds every whole period of PRN 32, 11 and 31.

![A GPS satellite found by the simulated design](gps.png)

## 11. Software and operating system

- **Ubuntu 24.04** for the KR260. The repository holds what we add to it, not the system itself: the
  [device tree overlay, and an install script](../board/kr260) that also builds the `u-dma-buf` kernel module (BSD 2-Clause). The
  module compiles for the kernel 6.8.0-1047-xilinx, and the overlay fits its device tree of the KR260, and that of the kernel
  6.8.0-1015 in Ubuntu's image. The boot firmware has to be 01.02 or later. To confirm on the board: that all of it works.
- **Python first**, through UIO for registers and interrupts and `u-dma-buf` for contiguous buffers.
- **A kernel driver later**, on the same hardware, under "Dual BSD/GPL": the kernel needs a licence
  compatible with the GPL.
- The same Python drives the simulation and the board. Code meant for both uses a small interface with
  read, write, allocate and wait for interrupt, and never cocotb or `cocotbext-axi` directly. There is
  one implementation for simulation, `coco_hardware_1_0.py`, and one for the board, `kr260_1_0.py`.

## 12. Verification

- Every block has a cocotb testbench with random stalls on every stream and a seed that VUnit controls.
- Signal processing blocks are compared bit for bit with a fixed point Python model, and the model with
  floating point numpy.
- NVC is the simulator for development and sign-off. GHDL is slower. It runs the same tests as a second
  opinion in CI, or once when a design is complete.
- The DMA is tested against our own memory model, `coco_axi_memory_1_0.py`, because that of
  `cocotbext-axi` has no latency. Ours has 280 ns, which is an assumption about the board's memory, to be
  measured there. It has many bursts open at a time, and random stalls. It reports an error if the hardware
  touches memory that software has not given to it, or software touches what the hardware still has.
- The tests use the driver that is meant for the board, `sgdma_1_0.py`.
- Timing diagrams in the documents are recorded in simulation. A test fails if a block no longer does what its
  diagram shows.

## 13. Licences

- New files: BSD 2-Clause, with an SPDX line. Files adapted from SiriusHDL keep the copyright notice of
  Associated Universities, Inc. and their BSD 3-Clause licence, in `licenses/`.
- SiriusHDL parts that can be used: rounding and saturation, the complex multiplier, the FFT butterfly
  and twiddle tables, the FFT models. The multiplier needs widening for 27-bit data.
- SiriusHDL parts that cannot: FIFOs, stream buffers and dual port memory (they rely on CERN code under
  the Solderpad licence), the AXI crossbar, clock crossing and stream to memory writer (Apache 2.0) and
  the AXI width adapter (MIT).
- Its FFT is not usable as a whole: the size is fixed when it is built, the input cannot be stalled, and
  it expects a header of its own.
- The layout of the registers of `axil_fpga_version` is that of `aximm_fpga_version` in SiriusHDL, so that the
  same software can read both. The code is new.
- Test tools that are installed and not copied here are not affected: VUnit (MPL 2.0), VCST and
  `cocotbext-axi` (MIT), and cocotb (BSD).
- cheby has the GPL, but the files that it generates do not. Its [README](https://pypi.org/project/cheby-hdl/1.8.0/)
  says: "Code generated by Cheby is under your license (the one of the source file)." The source files are
  `ip/*/cheby/*.cheby`, which have the BSD 2-Clause licence.
- `scripts/check_licences.py` finds files without a licence.

## 14. Milestones

1. **Skeleton**: packet header, build and test flow, stream register and settings reader. *Done.*
2. **Loopback**: DMA in → router → DMA out, with headers, several channels, stalls and aborts. *Done in
   simulation.*
3. **Block shell** with gain control, the coefficient memory and the multiplier. *Done in simulation.*
4. **FFT**, forward and inverse, 8K. *Done in simulation.*
5. **Correlator** from end to end against a numpy model. *Done in simulation, with
   a reference of 4096 samples and frames of 8192.*
6. **Board**: [top level](../ip/kr260/docs/kr260_1_0.md) with the processor block, Ubuntu overlay, the same Python tests on the KR260. *The bitstream meets its
   timing, and the self test passes in the simulation of the top level. Not yet on a board.*
7. **Down converter**: NCO and decimating FIR. *Done in simulation.*
8. **CFAR detector**. *Done in simulation.*
9. **Arbitrary resampler**. *Done in simulation.*
10. **GPS satellites in a recording**, with all blocks on one route. *Done in simulation.*
