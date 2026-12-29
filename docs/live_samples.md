<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# Live samples

How samples that never stop get into memory, and from there into the FPGA.

```mermaid
flowchart LR
  radio["usrp_source<br/>a USRP over USB"] --> ring[("Ring of samples<br/>64 MB, 0.3 s")]
  file["play_samples<br/>a recording"] --> ring
  ring -- "DMA" --> fpga["Front end in the FPGA"]
  fpga -- "DMA" --> bands[("A ring for each band<br/>192 MB, 1.6 s or more")]
  bands -- "DMA" --> receiver["Tracking block and<br/>live receiver"]
  bands --> finder["Search for satellites"] --> receiver
  receiver --> log["A file for Google Earth"]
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
| [live_receiver_1_0.py](../dsp_coproc_python/gnss/live_receiver_1_0.py) | Looks for satellites and gives a position every 0.2 s, for as long as there are samples |
| [drive_receiver_1_0.py](../dsp_coproc_python/gnss/drive_receiver_1_0.py) | The program for a drive, with all of these parts |
| [finder_1_0.py](../dsp_coproc_python/gnss/finder_1_0.py) | The search, in a process of its own |
| [knowledge_1_0.py](../dsp_coproc_python/gnss/knowledge_1_0.py) | Orbits, place and oscillator, on the disk for the next start |
| [live_tracking_1_0.py](../dsp_coproc_python/gnss/live_tracking_1_0.py) | Follows satellites that come and go |
| [motion_1_0.py](../dsp_coproc_python/gnss/motion_1_0.py) | A Kalman filter over the position, the speed and the clock |
| [track_file_1_0.py](../dsp_coproc_python/gnss/track_file_1_0.py) | Writes the way of a drive, and makes files for Google Earth, Google Maps and others from it |
| [nmea_1_0.py](../dsp_coproc_python/gnss/nmea_1_0.py) | Reads what another GPS receiver says, such as the one on the board of the radio |
| [clock_log_1_0.py](../dsp_coproc_python/clock_log_1_0.py) | The time of each sample, if the radio corrects its clock |
| [play_samples](../software/sample_ring/play_samples_1_0.c) | Plays a recording into the ring in real time |
| [usrp_source](../software/usrp_source/README.md) | Live samples from a USRP B210 or one like it. Links to a library under the GPL, and can be removed |
| [channelizer](../ip/channelizer/docs/channelizer_1_0.md) | The front end for the FPGA of the radio, so that USB carries only the bands |

**Nothing of this has run on the board yet.** The program for a drive has had simulated samples in a ring, with the model of the tracking block, and a recording of
real signals from a file. In its tests stand-ins take the place of the DMA. If the processor of the board is fast enough is not known.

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

- **A packet for each band,** with 24576 new samples at 61.44 MSPS, which are 0.4 ms, and those before them that the filter needs. All of them take the same
  route, one after the other. That is 188 of the 450 million samples a second that it can take.
- **Where packets begin:** the DMA reads from a multiple of 4 samples on and writes blocks of 64. So the bands do not begin at exactly the same time, but up to
  2 samples of the wide stream apart. Each ring says at which time its sample 0 was taken, and the receiver counts with that.
- **What came too late is missing.** If samples were written over before the DMA has read them, the bands have zeros there, and their lists of gaps say so.
  The numbers of the samples go on. Gaps that the radio has left are only in the list of the first ring.
- **All bands together reach back 1.6 s,** GPS, Galileo and B1C alone 3.6 s. A search needs up to 0.52 s of samples from before it begins.
- **The rings of the bands are not in the cache,** because the FPGA writes them all the time. A processor reads them slowly, so only what the search needs.

The test `live_front_end` of the [complete design](../ip/dsp_coproc/docs/dsp_coproc_1_0.md) takes a ring through the simulated VHDL this way. The bands are those of
the model, bit for bit. In `live_front_end_too_late` the samples are written over again and again, before and while the DMA reads them. In
`gps_followed_in_a_ring` the tracking block follows four satellites with samples out of a ring.

## A receiver for a drive

The [first receiver](gnss_receiver.md) looks for its satellites once, and its antenna must not move. The live one is for a car with up to 45 m/s (100 mph) that brakes
with up to 10 m/s².

1. **It looks for all satellites of GPS, one after the other.** The first position comes when four of them have said what time it is, which GPS does every 6 s, and when
   their orbits are known. Without a file these come with the data, in 18 to 36 s.
2. **From then on it knows where to look.** A search over some 100 Hz instead of 19 kHz takes little time. One that is found again counts at once, because
   the position also says what time it must be sending.
3. **A satellite counts only while its signal is there,** in both halves of each 0.1 s. After 0.5 s without it, it is given up and looked for again.
4. **A Kalman filter makes the way.** It knows how a car moves and how steady the clock is, so it needs fewer than four satellites for some time. A new
   position without the filter, from all satellites of the moment, shows if the filter is wrong, or which satellite is.
5. **It trusts weak signals less.** One that has something in its way, or comes from a wall, has gone a longer way. In the recording of real signals one satellite is
   67 degrees up and 14 dB weaker than the others, and its distance is 7 to 11 m too long. By its elevation alone it counted as one of the best, and the last
   position was 7.3 m off in place of 1.4 m.

**The carrier loops** have 18 Hz instead of 12. In a simulated drive that brakes with 8 m/s² and turns, each with three satellites:

| Signal strength | Largest error with 12 Hz | With 18 Hz |
| --- | --- | --- |
| GPS, 45 dB-Hz | 0.10 turns | 0.05 turns |
| GPS, 35 dB-Hz | 0.14 turns | 0.08 turns |
| GPS, 30 dB-Hz | loses the phase of all three | loses that of two |
| Galileo, 45 dB-Hz | 0.10 turns | 0.05 turns |
| Galileo, 35 dB-Hz | 0.13 turns | 0.11 turns |
| Galileo, 30 dB-Hz | 0.21 turns | 0.22 turns |

**Hard places,** with 7 satellites of GPS alone, sampled with 2 MSPS:

| | Position off by |
| --- | --- |
| Free view, up to 40 m/s | 1 to 5 m |
| A street with high houses for 12 s, only 3 satellites, the car brakes and turns | up to 5 m |
| A tunnel of 4 s, in which the car brakes from 30 to 12 m/s and turns | up to 30 m at its end, which the filter says itself. 8 m again 1.4 s after it |

These numbers are from the simulator: it has no signals that come from walls, which are the largest error in a real street. How much less a weak signal counts is the
usual rule for receivers in cars, tried with one recording of 15 s. A real drive has to show if it is right.

**The file of a drive** has a line for each position, and is on the disk every second, so it can lose one second when the power goes off. Afterwards

```
python -m dsp_coproc_python.gnss.track_file_1_0 drive.csv
```

makes `drive_earth.kml` for Google Earth, with colours for the speed and the time, `drive.kml` for Google Maps (in My Maps, "Import"), and `drive.gpx`.

### Next to another receiver

`usrp_source --gps drive.nmea` writes down what the [GPS receiver on the board of the radio](../software/usrp_source/README.md#the-gps-receiver-on-the-board-of-the-radio)
says. Any other receiver that writes NMEA sentences will do too:

```
python -m dsp_coproc_python.gnss.track_file_1_0 drive.csv --reference drive.nmea
```

All three files then have its way as a thin line beside ours, and the program says how far ours was beside it: half of the positions less than so many metres, 95 %, and
all. The reference is not the truth. It is wrong by some metres itself, and its antenna is in another place on the roof.

## The program for a drive

```
build/software/usrp_source --memory /dev/dsp-coproc-samples &
python -m dsp_coproc_python.gnss.drive_receiver_1_0 drive.csv
```

It waits for the samples, and ends with Ctrl+C or when they end. Every 5 s it says how many satellites it has, where it is, and how far it is behind the samples.
`--signals gps,galileo,b1c,b1i,glonass` takes more than the first two. `--orbits` reads a file with the orbits of the day.

- **One process has the FPGA:** the front end is a thread in C, and the receiver another one. The search is a process of its own, and only reads the rings.
- **The disk is a third thread.** An SD card may need longer for a write than the samples stay in memory.
- **The next start is a warm one.** `receiver_state.json` has the orbits, the last place and what the oscillator was off by, as it was up to a minute before the power
  went off. If they are less than 6 hours old, the satellites that must be up are looked for first, within 1 kHz. In a simulation all seven were followed after
  1.2 s, with a clock that was wrong by a minute and a place that was 3.5 km off. The position comes when four of them have said the time, which each does every 6 s.
- **If it is too slow,** samples are written over before they were used. Then it goes on with the newest ones, as after a tunnel, and from then on it follows a quarter
  fewer satellites, but at least 8. `--most` sets how many it begins with.
- **`--clock drive.nmea`** takes from the same file how wrong the oscillator of the radio is, as its FPGA has just measured it. The first search for each satellite then
  goes over ±5 kHz instead of ±9.5 kHz. Nothing depends on that: without the file, without an antenna at the other receiver, or if the number is wrong,
  the next search is as wide as without it. Once there is a position the receiver knows its clock better than that. Not together with `usrp_source --correct`:
  then the samples do not have this error any more.
- **Dates:** a satellite says only every 30 s which week it is. Positions from before that get their date afterwards.

**Without the board** it takes one of the [recordings](gnss_receiver.md), with the model of the FPGA, which is 5 to 13 times slower than real time:

```
python -m dsp_coproc_python.gnss.drive_receiver_1_0 drive.csv --recording test-data test_data/GPS-L1-2022-03-27_15M36.sc16 --orbits build/gnss/BRDC00IGS_R_20220860000_01D_MN.rnx
```

These are 15 s of real signals, and the place of the antenna is known. With GPS and Galileo there are 25 positions from 10 s on, when enough satellites have said the
time. The first one is 7 m off, the last one 1.4 m, with 13 satellites.

## Samples as if the oscillator had been right

The receiver does not need this, and does not use it: an oscillator that is too fast moves the carrier and the code of a satellite together, just like a clock that
moves away, and with the position the receiver finds out by how much. It is for other signals, where the frequency and the sample rate have to be right.

[clock_correction_1_0.py](../dsp_coproc_python/gnss/clock_correction_1_0.py) is a model of it. `ClockCorrection(source, 7e-7)` gives the
samples of a radio whose oscillator was 0.7 ppm too fast as those of one that is right. The error may change with time.

- **Both halves** come from one number, the slip: how many samples the radio has made too many so far. The filters of
  [pkt_resampler](../ip/pkt_resampler/docs/pkt_resampler_1_0.md) take the sample from in between, and an oscillator turns the carrier back by `center / rate * slip` turns.
- **A satellite shows if it works,** because its carrier and its code have to fit each other. With simulated signals and an oscillator that is 0.7 ppm too fast:

| Corrected | Doppler wrong by | Code against the carrier | Drift of the clock that the receiver finds |
|---|---:|---:|---:|
| nothing | -1102.8 Hz | 0.00 chips/s | +0.70 ppm |
| the frequency alone (NCO) | 0.0 Hz | -0.72 chips/s | 0.00 ppm, and the code gets lost after 4 to 6 s |
| the rate alone (Farrow filter) | -1102.8 Hz | +0.72 chips/s | +0.70 ppm |
| both | 0.0 Hz | 0.00 chips/s | 0.00 ppm |

- **What it costs:** single tones up to 0.4 of the sample rate come out with an error below -74 dB. The correlation with a satellite loses 0.02 dB.
- **The FPGA can do it** with a route through the resampler, the NCO and the multiplier. An oscillator that is too slow needs steps below one sample: at 0.7 ppm and
  15.36 MSPS this is one result more every 93 ms. With the number of results in the settings of the resampler all packets still get the same size.
  `corrected_clock` is the test of that route in the complete design. Nothing uses it on its own.

## With a recording in the ring

```
make -C software/sample_ring
build/software/play_samples --memory /dev/dsp-coproc-samples --rate 61.44e6 --center 1582.5e6 --format sc8 recording.sc8
```

`--lose 1000000,5000` leaves samples out, as if a radio had lost them. A recording has to fit into memory: 8 bits at 61.44 MSPS are 123 MB a second.
Without the board, `--memory /dev/shm/samples --bytes 67108864` uses a file.

## The bands from the radio itself

A radio with room in its FPGA can make the bands before USB. The [channelizer](../ip/channelizer/docs/channelizer_1_0.md) is the block for that, and
`usrp_source --channelizer` the program: it writes three rings in place of one, and the front end of the coprocessor has nothing to do.

```
build/software/usrp_source --channelizer --memory /dev/dsp-coproc-bands &
python -m dsp_coproc_python.gnss.drive_receiver_1_0 drive.csv
```

| | Wide stream | Bands |
| --- | --- | --- |
| Rate over USB | 61.44 MSPS | 30.72 MSPS |
| With 8 bits | 123 MB a second | 61 MB a second |
| Filters | in the coprocessor, after the samples were in memory | in the radio |
| What can be done with the samples | anything, such as other bands later | only these three bands |

- **The drive program takes what is there.** If it finds the ring of the wide stream, it uses the front end. If it finds those of the bands, it uses them as they are.
- **A packet is a block:** 125 µs, first 1920 samples of the first band, then 640 of the second and 1280 of the third. All begin at the same time. UHD writes each
  part right to its place in its ring.
- **Lost samples** are zeros in all three rings, for the same time. If the radio ends a packet early, only what is missing of this block is zero.
- **The samples have the time of the radio:** the filters' delay is the same for all three, so for the receiver it is a part of the clock's error.

**With the right frequency and rate:** the FPGA of the radio can also correct its oscillator before it makes the bands, with the
[model above](#samples-as-if-the-oscillator-had-been-right) in hardware. `usrp_source --channelizer --correct gps --correction-log clock.log` does that with the GPS receiver on
the board, and `--correct -0.73` with a value that is known. The receiver for navigation satellites does not need it, but other signals do. Without `--correct` nothing changes. The
[description of the program](../software/usrp_source/README.md#as-if-the-oscillator-had-been-right) says how accurate it is, and how to get the exact time of a sample.

## The radio

A B210 has the AD9361 of Analog Devices, which takes all of L1 at once with 61.44 MSPS and filters of 56 MHz: GPS, Galileo, BeiDou and GLONASS, from 1559 to 1606 MHz.
The channelizer needs this rate. [What has been tried](../software/usrp_source/README.md) with a real radio so far worked. The wide stream also works with 56 MSPS, if USB or the processor cannot take more:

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
