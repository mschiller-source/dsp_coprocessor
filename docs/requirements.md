# DSP Coprocessor requirements

Status: draft, 2026-12-23. **Decided** items come from the project owner. **Proposed** items are the
design that follows from them and still need approval. What is still to be decided is at the end.

## 1. Purpose

Speed up software defined radio functions in the FPGA fabric of a Xilinx KRIA KR260
(Zynq UltraScale+, `xck26-sfvc784-2LV-c`). All data starts and ends in software on the ARM
processor; there is no ADC. The first application is a frequency domain correlator.

## 2. Decided

| # | Topic | Decision |
| --- | --- | --- |
| D1 | First application | Correlator: DMA → FFT → coefficient memory → complex multiplier → IFFT → DMA |
| D2 | Rate | One complex sample per clock at 250 MHz |
| D3 | Control | Data moves in packets. A header carries capture time, capture frequency, antenna element or beam number, the list of blocks to go through, and the settings of each block. Stored coefficients are the exception and are loaded separately |
| D4 | Route length | Up to 16 blocks in a row before the data returns to software |
| D5 | Sample width | 32-bit I and 32-bit Q through the router. Blocks may use fewer bits inside, with gain control to match |
| D6 | FFT size | 8K FFT and 8K IFFT, fully pipelined if it fits |
| D7 | Packet length | Long. A packet ends when the settings have to change |
| D8 | Time and frequency | Encoded as in VITA 49.2. The packet itself is our own format |
| D9 | CFAR output | Detections go to software through a DMA channel |
| D10 | Software | Python in Linux user space first, a kernel driver later |
| D11 | Operating system | Ubuntu 24.04 on the KR260 |
| D12 | Target | Xilinx DSPs, block RAM and UltraRAM. Intel is not a target for now |
| D13 | Licence | BSD only. Anything else is written from scratch |
| D14 | Hardware | On order. Simulation only until it arrives, so no ILA |
| D15 | Languages | VHDL for the FPGA; Python testbenches with VCST, VUnit and cocotb. No Xilinx IP |
| D16 | NCO and coefficients | Blocks with one input and two outputs. The packet flows through them unchanged to the first output. The second output is the generated stream, aligned with it. Usually both go to the two inputs of the next block, such as the multiplier, but each can be routed on its own |
| D17 | Coefficient memory | Holds several sets, their number a generic. The header chooses the set and the block length after which the coefficients repeat. At least 18-bit I and 18-bit Q |
| D18 | Settings | Each block defines its own settings, as many as it needs. No block needs to know about those of another |
| D19 | Start of a packet | Every packet starts fresh. The NCO starts at a phase given in the header. The FIR starts with zeros in its delay line, and the first output samples being wrong is accepted |
| D20 | FIR coefficients | 18 bits, real, the same for I and Q, loaded over AXI registers |
| D21 | Reference length | Up to 4096 samples |
| D22 | Packet header | The layout of section 4 |
| D23 | Editor | The repository has the project file of the VHDL LS extension, kept up to date with the library |
| D24 | NCO | 48-bit tuning word and starting phase, programmable phase dither, at least 18-bit I and Q from one quarter-sine table in a dual-port RAM. SFDR of at least 80 dB, preferably more than 100 dB |

## 3. Overview (proposed)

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
with two outputs. The two routes planned first:

```
Correlator:      DMA in ─► FFT ─► coefficient ═╤═► multiplier ─► IFFT ─► DMA out
                                  memory       ╘═►
Down converter:  DMA in ─► NCO ═╤═► multiplier ─► decimating FIR ─► DMA out
                                ╘═►
```

- The number of DMA channels in each direction is a generic: built as 2 in and 1 out, designed for
  up to 8 and 8.
- The blocks of section 8 come to 12 router inputs and 10 router outputs, counting two FFTs, two inputs
  on the multiplier and two outputs each on the NCO and the coefficient memory.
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
| | 48 | Samples in memory: 0 is 16+16 bit, 1 is 32+32 bit |
| | 49 | Source is 0 an antenna element, 1 a beam |
| | 51:50 | TSI, VITA 49.2 code: none, UTC, GPS, other |
| | 53:52 | TSF, VITA 49.2 code: none, sample count, picoseconds, free running |
| | 59:56 | Entry: the hop the packet goes to first, normally 0 |
| | 60 | Entry: 1 is the second input of that hop |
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
- Every block passes the header on unchanged, on both outputs if it has two. Software gets it back in
  front of the results exactly as it sent it. Software knows the route, so it works out the delay and
  the output sample rate itself.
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

## 5. Streams between blocks (proposed)

AXI-Stream with 64-bit TDATA (I in 31:0, Q in 63:32), TLAST, and 3 bits of TUSER: header word,
saturated, error. No TKEEP, TSTRB, TID or TDEST. Every block honours TREADY at all times. With no
ADC, stalling loses nothing.

## 6. Routes (proposed)

A long packet occupies every block on its route at once. This has two consequences:

1. **A route cannot use the same block twice.** The front of the packet would wait for a block that
   the rest of the same packet still occupies. The correlator therefore has two FFT instances.
2. **Two packets that share blocks in a different order can block each other forever.** The route
   controller prevents this: it reads the header and starts a packet only when *all* blocks on its
   route are free, then reserves them together. Each is released when the packet's TLAST leaves it.
3. **Two outputs that part must not meet again behind different delays.** If one output of the NCO goes
   to the multiplier directly and the other through an FFT, the multiplier waits for the FFT, the direct
   path fills up, the NCO stops, and the FFT never gets the rest of its frame. Both outputs going
   straight to the same block is always safe, and so is each going somewhere that never meets the other.

Packets with no block in common run at the same time. Software can abort one route without disturbing
the others.

Two packets from software can also meet in one block, one on each input. Both then have the same tag and
the same list of hops, each with its own entry, and they start only when both are there.

How the route controller of `pkt_router` works, beyond that:

- **Block numbers** are positions in a table that the design gives the router. Block n is DMA channel n
  to software; the processing blocks come after those.
- **Bad packets** are dropped before they reach a block, up to their TLAST: a header this version does
  not understand, a packet that ends inside its header, an unknown block, or a route that is not possible.
  The channel's registers count them and give the reason of the last one.
- **No starvation:** the first packet that has to wait for a block claims all the blocks it needs. Nothing
  else can start on those until it did.
- **Two packets that meet** must come on two different DMA channels. If there are several such pairs, all
  channels must have them in the same order; otherwise each waits for the other's partner. Stopping one of
  the channels resolves that.
- Between two packets a block is idle while the route of the next one is checked and connected: roughly
  30 clocks, and 8 more for each block on it (counted from the design, not measured). This does not
  matter for long packets.

## 7. What all blocks share

A common shell, `pkt_shell`, around each block sends the header on, picks out the settings of this
block, handles stalls and flags, and adds gain control. The block inside sees only samples and settings.

The first settings word of such a block is its gain word:

| Bits | Field | Effect |
| --- | --- | --- |
| 7:0 | input shift | First input times 2^-shift, then rounded to the width the block works at |
| 15:8 | second input shift | The same for the second input |
| 23:16 | output shift | Result times 2^-shift, then rounded to 32 bits |
| 49:32 | output gain | Result times gain / 65536, before the output shift: -2 to almost 2 |

- Shifts are -16 to 15; a negative one makes the samples larger. All of them round to the nearest, to
  even in the middle, and saturate. Saturation anywhere sets the flag at the end of the packet.
- With shifts of 0 and a gain of 65536 full scale stays full scale.
- Up to 27-bit data with 18-bit coefficients fits one DSP48E2 per real multiplication, so blocks work
  with 27-bit data and 18-bit coefficients.
- The first output of a block with two outputs is the input bit for bit: no shift, gain or rounding.
  Its output gain and shift apply to the generated stream on the second output. That stream has its 18
  bits at the top of the 32, where the multiplier takes them from without loss.
- A packet whose settings for a block are missing, of another length or not allowed is not processed. Its
  header goes on, followed by one empty word with the error flag, so software hears about it.
- Two inputs of different length are cut to the shorter one, with the error flag.

## 8. Blocks

| Block | Needed for | Notes |
| --- | --- | --- |
| Scatter gather DMA | correlator | `axi_sgdma`, see below |
| Router and route controller | correlator | `pkt_router`, sections 3 and 6 |
| Block shell with gain control | correlator | `pkt_shell`, section 7 |
| FFT | correlator | `pkt_fft`, two of them, each forward or inverse. One input, one output, see below |
| Complex multiplier | correlator | `pkt_complex_mult`. Two inputs, sample by sample. The second is rounded to 18 bits. The product has one bit to spare inside, so a sum up to twice full scale can be brought back with the output shift |
| Coefficient memory | correlator | `pkt_coeff_memory`. One input, two outputs, see below |
| NCO | down converter | `pkt_nco`. One input, two outputs, see below |
| Decimating FIR | down converter | Real 18-bit coefficients, the same for I and Q, loaded over AXI-Lite. The delay line starts with zeros in each packet, so the first output samples, until it has filled, are wrong. They are not removed. Sizes to be agreed before its design starts |
| Arbitrary resampler | later | Sizes to be agreed |
| CFAR detector | later | Detections as a packet to a DMA channel |

All of them come together in `dsp_coproc`. The numbers that packet headers use for the blocks, and the
registers, stay where they are when a DMA channel or a block is added:

| Block number | Block | Registers |
| --- | --- | --- |
| 0 to 7 | DMA channels to software, as many as there are | 0x0000 |
| 8 | Coefficient memory | [0x1000](../ip/pkt_coeff_memory/docs/pkt_coeff_memory_regs_1_0.md) |
| 9 | Complex multiplier | none |
| 10, 11 | FFT | none |
| 12 | NCO | none |

The **DMA** has 1 to 8 channels each way, set by generics, with one 128-bit AXI master and 40-bit
addresses. Its registers are described in [ip/axi_sgdma/docs](../ip/axi_sgdma/docs/axi_sgdma_channel_regs_1_0.md).

- Each channel has a ring of descriptors in DDR. A descriptor is 32 bytes: buffer address; length and
  flags; status, written by the hardware; one word for software.
- From software, buffers start at a multiple of 16 bytes and are a multiple of 16 long; the last one of a
  packet can be any multiple of 4. The header can have a buffer of its own if it is a multiple of 16
  bytes long, for which `to_bytes(align=16)` adds an unused word if needed.
- To software, buffers start at and are a multiple of 256 bytes, and every packet starts in a new one. The
  status tells the bytes, start and end of packet, saturation and error. It is written only when all of the
  data is in memory.
- A burst is requested only when its channel has room for all of it, or has all of its data. A channel that
  is stalled cannot hold up another, and without buffers a packet waits; nothing is lost.
- Samples of 16+16 bits go to the top of the 32+32 on the way in. On the way out they are rounded to even
  and saturated, and saturation sets the flag.
- Clearing a channel's enable bit stops it at once, also in the middle of a packet. The packet then ends
  with the error flag, so that the blocks on its route become free. To lose nothing, wait for the `busy`
  bit first. Bus errors and descriptors that are not allowed stop the channel in the same way.

The **FFT** takes 8 to 8192 points, one sample per clock, in frames that follow each other. Every packet can
have another size and direction. Its settings, in the two words after the gain word:

| Word | Bits | Field |
| --- | --- | --- |
| 1 | 7:0 | Size as a power of 2: 3 to 13 |
| 1 | 8 | Inverse transform |
| 1 | 9 | The output starts at the most negative frequency instead of 0 |
| 1 | 10 | The input starts at the most negative frequency instead of 0, for an inverse transform |
| 1 | 31:16 | Overlap: each frame starts with this many samples of the one before. Up to 4096, and less than the size |
| 1 | 47:32 | First output of each frame that is sent |
| 1 | 63:48 | Number of outputs of each frame that are sent |
| 2 | 25:0 | Right shift behind each stage, 2 bits each: 0 to 3. Bits 1:0 are for the last stage, bits 25:24 for the first one of 8192 points |

- **Width:** 27-bit data and 18-bit twiddle factors, one DSP48E2 for each real multiplication. In the fixed
  point model of 8192 points the noise is 105 dB below the signal and the spurs of a tone are more than
  110 dB below it. The twiddle factors set this limit; the data path alone would reach 133 dB.
- **Scaling:** each stage can double the values. A shift of 1 in every stage cannot overflow, as long as no
  sample has a magnitude above full scale, and gives 1/N of the sum. For signals like noise a shift in every
  second stage keeps more bits. Every shift rounds to even and saturates, and saturation sets the flag.
- **Stages:** 13 butterflies in pairs (radix 2^2) with 6 complex multipliers. A smaller size bypasses the first
  ones. The inverse is the same transform with I and Q exchanged at both ends.
- **Order:** the input is in normal order. A memory puts the output in normal order too.
- **Ends of a packet:** the overlap of the first frame is zeros, and zeros fill up the last frame. The output
  is always whole frames, so it can be longer than the input.
- **Overlap/save** with a reference of L samples: overlap = L - 1 in the forward transform, and first output =
  L - 1, number = N - L + 1 in the inverse one.
- **Stalls:** the stages never stop. The last sample of a frame waits until there is memory for all of its
  results. That memory holds 3 frames of 8192 points, which full speed needs; with 2 (a generic) it takes 2
  UltraRAMs less, and frames of 8192 are 1 % slower.

The **NCO** makes exp(2j * pi * phase) for each sample, with the cosine in I and the sine in Q, 18 bits each.
Its settings, in the four words after the gain word, where 2^48 is a full turn:

| Word | Bits | Field |
| --- | --- | --- |
| 1 | 47:0 | Phase step for each sample: frequency / sample rate * 2^48. Negative for a negative frequency |
| 2 | 47:0 | Phase of the first sample |
| 3 | 47:0 | What the phase step grows by with each sample, for a linear chirp. Can be negative |
| 4 | 5:0 | Dither: 0 for none, or the number of random bits, 1 to 48, added to the phase of each sample |
| 4 | 63:32 | Seed of the random numbers |

- **Resolution:** 0.44 µHz at 125 MSPS.
- **Start:** every packet starts at the phase in its header, and the phase only moves when a sample does. To
  go on from the packet before, software works out the settings that follow: `Nco.after` in `blocks_1_0.py`.
- **Table:** a quarter of a sine, 1024 values of 18 bits, in one RAMB18. Its two ports read the sine and the
  cosine in the same clock. Each is the slope of the other, so 17 more bits of the phase correct both to the
  first order, with 3 DSPs. Without that the same table would have spurs at -72 dB, and dither alone would
  leave noise at -60 dB.
- **SFDR:** no spur can be above -101.9 dB at any frequency, because no sample is further than that from the
  exact one. The worst case found is 104.4 dB, at 1/8 of the sample rate. A frequency that does not repeat
  after a few samples has about 130 dB.
- **Dither** helps at the frequencies that do repeat. 29 bits are the best choice: the worst cases found go
  from 104.4 dB to 111 dB or more, for 1 dB more noise. From 31 on each bit adds 6 dB of noise. The same seed
  gives the same random numbers in every packet, so software that adds up packets should give each another one.

![Spectrum of the simulated NCO](nco.png)

Settings of the **coefficient memory**, in the word after the gain word: the set in bits 15:0, and the
block length from 1 to the size of a set in bits 47:32. The
first sample of a packet gets coefficient 0; after a block length of samples it starts again at 0.
Generics give the number of sets (4) and the size of a set (8192). A coefficient is 18+18 bits, two to
a 72-bit UltraRAM word, and software writes it in two AXI-Lite accesses, I and then Q. Software must not
write a set that a packet is using; a status register shows which one is, and a write to it is refused
and reported.

## 9. The correlator

With an 8K FFT and a reference of L samples, each FFT frame yields 8192 - L + 1 new samples:

| Reference length | Input rate at 250 MHz |
| --- | --- |
| 1024 | 219 MSPS |
| 2048 | 188 MSPS |
| 4096 | 125 MSPS |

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
| Input rate | 125.0 MSPS | 125.0 MSPS |

The echoes differ from the theory because of the noise at the peak itself. All FFT stages shift by one, so
nothing can overflow, and the gain at the end makes up for it. `run.py` draws this plot after the
tests, also in CI. The driver for it is `dsp_coproc_python/correlator_1_0.py`.

What exists has been routed for the KR260 part, without the processor block, at 250 MHz:

| | LUT | Block RAM | UltraRAM | DSP | Slack |
| --- | --- | --- | --- | --- | --- |
| DMA and router, 2 + 1 channels from + to software | 2,968 (2.5 %) | 6 | | | 0.53 ns |
| DMA and router, 8 + 8 channels, the most there can be | 15,345 (13 %) | 32 | | | 0.22 ns |
| `dsp_coproc`: 2 + 1 channels, coefficient memory and multiplier | 6,080 (5.2 %) | 6 | 4 | 8 | 0.46 ns |
| `pkt_fft`: one FFT of up to 8192 points | 8,632 (7.4 %) | 9 | 9 | 26 | 0.57 ns |
| `dsp_coproc`: 2 + 1 channels, coefficient memory, multiplier and two FFTs | 23,844 (20 %) | 24 | 22 | 60 | 0.44 ns |
| `pkt_nco` | 1,250 (1.1 %) | 0.5 | | 5 | 0.90 ns |
| `dsp_coproc`: the same and the NCO | 25,850 (22 %) | 24.5 | 22 | 65 | 0.41 ns |

The part has 144 block RAMs, 64 UltraRAMs and 1,248 DSPs. Both FFTs are fully pipelined; there is
no need for a smaller batch design.

Memory bandwidth: a stream is 1 GB/s with 16+16 bit samples and 2 GB/s with 32+32. One 128-bit
port carries at most 4 GB/s in each direction, and the DDR peaks at 19.2 GB/s. Two inputs of 32+32
bits would need all of one port, so 16+16 is the normal format in memory.

## 10. Software and operating system

- **Ubuntu 24.04** for the KR260. The repository holds what we add to it, not the system itself: the
  device tree overlay, the build of the `u-dma-buf` kernel module (BSD 2-Clause), the Python package
  and an install script. To confirm on the board: the boot firmware that
  goes with this version, the
  overlay for the AXI port and interrupt, and that the kernel headers allow building the module.
- **Python first**, through UIO for registers and interrupts and `u-dma-buf` for contiguous buffers.
- **A kernel driver later**, on the same hardware, under "Dual BSD/GPL": the kernel needs a licence
  compatible with the GPL.
- The same Python drives the simulation and the board. Code meant for both uses a small interface with
  read, write, allocate and wait for interrupt, and never cocotb or `cocotbext-axi` directly. There is
  one implementation for simulation and one for the board.

## 11. Verification

- Every block has a cocotb testbench with random stalls on every stream and a seed that VUnit controls.
- Signal processing blocks are compared bit for bit with a fixed point Python model, and the model with
  floating point numpy.
- NVC is the simulator for development and sign-off. GHDL is slower. It runs the same tests as a second
  opinion in CI, or once when a design is complete.
- The DMA is tested against our own memory model, `coco_axi_memory_1_0.py`, because that of
  `cocotbext-axi` has no latency. Ours has the 280 ns of the board's DDR, many bursts open at a time, and
  random stalls. It reports an error if the hardware touches memory that software has not given to it.
- The tests use the driver that is meant for the board, `sgdma_1_0.py`.

## 12. Licences

- New files: BSD 2-Clause, with an SPDX line. Files adapted from SiriusHDL keep the copyright notice of
  Associated Universities, Inc. and their BSD 3-Clause licence, in `licenses/`.
- SiriusHDL parts that can be used: rounding and saturation, the complex multiplier, the FFT butterfly
  and twiddle tables, the FFT models. The multiplier needs widening for 27-bit data.
- SiriusHDL parts that cannot: FIFOs, stream buffers and dual port memory (they rely on CERN code under
  the Solderpad licence), the AXI crossbar, clock crossing and stream to memory writer (Apache 2.0) and
  the AXI width adapter (MIT).
- Its FFT is not usable as a whole: the size is fixed when it is built, the input cannot be stalled, and
  it expects a header of its own.
- Test tools that are installed and not copied here are not affected: VUnit (MPL 2.0), VCST and
  `cocotbext-axi` (MIT), cocotb (BSD), and cheby, whose GPL does not extend to the code it generates.

## 13. Milestones

1. **Skeleton**: packet header, build and test flow, stream register and settings reader. *Done.*
2. **Loopback**: DMA in → router → DMA out, with headers, several channels, stalls and aborts. *Done in
   simulation.*
3. **Block shell** with gain control, the coefficient memory and the multiplier. *Done in simulation.*
4. **FFT**, forward and inverse, 8K. *Done in simulation.*
5. **Correlator** from end to end against a numpy model. *Done in simulation, with
   a reference of 4096 samples and frames of 8192.*
6. **Board**: top level with the processor block, Ubuntu overlay, the same Python tests on the KR260.
7. **Down converter**: NCO, *done in simulation*, and decimating FIR. Then the resampler and CFAR.

## 14. Still to be decided

| When | What |
| --- | --- |
| Before the FIR | Number of taps, range of decimation |
| Before the resampler | Range of ratios, quality |
| Before the CFAR | Averaging types, window sizes, content of a detection |
