<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# Live samples

How samples that never stop get into memory, and from there into the FPGA.

```mermaid
flowchart LR
  radio["usrp_source<br/>a USRP over USB"] --> ring[("Ring of samples<br/>64 MB, 0.3 s")]
  file["play_samples<br/>a recording"] --> ring
  ring -- "DMA" --> fpga["Front end in the FPGA"]
  fpga -- "DMA" --> bands[("A ring for each band<br/>64 MB, 0.5 s")]
  bands -.-> receiver["Tracking block and receiver"]
  ring --> others["Other programs"]
```

| Part | |
| --- | --- |
| [sample_ring](../software/sample_ring/sample_ring_1_0.h) | The ring, for C |
| [sample_memory](../software/sample_ring/sample_memory_1_0.h) | Its memory: a device of `u-dma-buf` on the board, or a file for tests |
| [sample_ring_1_0.py](../dsp_coproc_python/sample_ring_1_0.py) | Both for Python |
| [front_end](../software/front_end/front_end_1_0.h) | Sends the ring through the front end in the FPGA, into the rings of the bands |
| [live_front_end_1_0.py](../dsp_coproc_python/gnss/live_front_end_1_0.py) | The same for Python, with the bands of the receiver |
| [ring_samples_1_0.py](../dsp_coproc_python/gnss/ring_samples_1_0.py) | A part of a ring as samples for the receiver. The tracking block reads them where they are |
| [play_samples](../software/sample_ring/play_samples_1_0.c) | Plays a recording into the ring in real time |
| [usrp_source](../software/usrp_source/README.md) | Live samples from a USRP B205mini. Links to a library under the GPL, and can be removed |

**What is still missing:** a receiver that runs all the time. The one of today looks for its satellites once, at the beginning, and gives its positions at the end.
Nothing of this has run on the board yet.

## The ring

- **One program writes and never waits,** because a radio does not wait either. Any number of others read. One that is too slow finds out, with
  `sample_ring_intact()`, and has to go on with newer samples.
- **The number of a sample is its time.** Sample n was taken n / rate seconds after the first one. Samples that got lost are there as zeros, so that a receiver keeps
  its time and its satellites over a short gap. A list says where the last 256 gaps are.
- **The FPGA reads from the same memory.** A sample is 4 bytes, I and Q with 16 bits each, which is a format of the DMA. Nobody copies it again.
- **Every piece is in one piece.** The beginning of the ring is repeated behind its end, as long as the longest piece that somebody reads. So
  packets that overlap, as the filters need them, can begin anywhere. For the DMA that is at a multiple of 4 samples.
- **Writer and readers share two files:** one of a few kB in `/dev/shm` with the numbers, and the samples. The writer says which samples it writes over
  before it does it. There is no lock, so nobody can stop somebody else.

## Through the front end

The [front end](../software/front_end/front_end_1_0.h) makes three narrow streams out of the wide one, as the [receiver](gnss_receiver.md) needs them. The
processor touches no sample: the DMA reads them out of the ring, and writes the results into the ring of their band.

- **A packet for each band,** with 24320 new samples at 56 MSPS, which are 0.43 ms, and those before them that the filter needs. All of them take the same
  route, one after the other. That is 173 of the 450 million samples a second that it can take.
- **Where packets begin:** the DMA reads from a multiple of 4 samples on and writes blocks of 64. So the bands do not begin at exactly the same time, but up to
  2 samples of the wide stream apart. Each ring says at which time its sample 0 was taken, and the receiver counts with that.
- **What came too late is missing.** If samples were written over before the DMA has read them, the bands have zeros there, and their lists of gaps say so.
  The numbers of the samples go on. Gaps that the radio has left are only in the list of the first ring.
- **The rings of the bands are not in the cache,** because the FPGA writes them all the time. A processor reads them slowly, so only what the search needs.

The test `live_front_end` of the [complete design](../ip/dsp_coproc/docs/dsp_coproc_1_0.md) takes a ring through the simulated VHDL this way. The bands are those of
the model, bit for bit. In `live_front_end_too_late` the samples are written over again and again, before and while the DMA reads them. In
`gps_followed_in_a_ring` the tracking block follows four satellites with samples out of a ring.

## With a recording

```
make -C software/sample_ring
build/software/play_samples --memory /dev/dsp-coproc-samples --rate 56e6 --center 1582.5e6 --format sc8 recording.sc8
```

`--lose 1000000,5000` leaves samples out, as if a radio had lost them. A recording has to fit into memory: 8 bits at 56 MSPS are 112 MB a second.
Without the board, `--memory /dev/shm/samples --bytes 67108864` uses a file.

## A radio with 56 MSPS

A B205mini can take all of L1 at once: GPS, Galileo, BeiDou and GLONASS, from 1559 to 1606 MHz. Ettus recommends not more than 56 MSPS.

| | 61.44 MSPS | 56 MSPS |
| --- | --- | --- |
| Decimation for GPS, Galileo and B1C | 4 to 15.36 MSPS | 4 to 14 MSPS |
| B1I | 12 to 5.12 MSPS | 10 to 5.6 MSPS |
| GLONASS | 6 to 10.24 MSPS | 5 to 11.2 MSPS |

The [front end](../dsp_coproc_python/gnss/front_end_1_0.py) chooses these by the rate. All of them have a whole number of samples in a millisecond, which the search needs.

What the radio changes, in the [simulation](gnss_receiver.md#with-signals-made-here) with 41 signals in 12 seconds:

| | Signals used | Signal strength next to what was sent | Mean position off by |
| --- | --- | --- | --- |
| 12 bits, oscillator off by 0.2 ppm, search ±6 kHz | 41 of 41 | -1.73 dB | 0.2 m |
| 8 bits, oscillator off by 2 ppm, search ±6 kHz | 40 of 41 | -1.80 dB | 0.1 m |
| 8 bits, oscillator off by 2 ppm, search ±9.5 kHz | 41 of 41 | -1.78 dB | 0.1 m |

- **8 bits are enough,** and only half the load for USB of 16. The simulated noise has a level of -30 dB of full scale. Strong disturbances, which need more room, are not in it.
- **The oscillator needs the wider search.** 2 ppm are 3.2 kHz at L1, on top of up to 5 kHz that the satellites have. So the receiver now searches ±9.5 kHz.
- **The rate should not be a multiple of 1.023 MSPS,** the rate of the chips. Then all chips have the same place between the samples, and the replica of the code can
  only move in steps. Calculated without noise, for GPS C/A and a satellite whose distance does not change:

  | Rate behind the front end | The code loop rests up to |
  | --- | --- |
  | 14 MSPS, from 56 | 0.3 m off |
  | 15.36 MSPS, from 61.44 | 0.2 m off |
  | 13 x 1.023 MSPS | 5 m off |
  | 14 x 1.023 MSPS | 10 m off |
