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
  ring -- "record_samples" --> files["Files, for later"]
  ring -- "send_samples and receive_samples" --> far[("The same ring on<br/>another computer")]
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
| [record_samples](../software/sample_ring/record_samples_1_0.c) | Writes one or more rings into files, see [Recording](#recording) |
| [recorded_rings_1_0.py](../dsp_coproc_python/gnss/recorded_rings_1_0.py) | Such files for the receiver |
| [send_samples](../software/sample_ring/send_samples_1_0.c), [receive_samples](../software/sample_ring/receive_samples_1_0.c) | Carry the rings to another computer, see [Over the network](#over-the-network) |
| [sample_message](../software/sample_ring/sample_message_1_0.h) | What these two say to each other, byte by byte |
| [ring_reader](../software/sample_ring/ring_reader_1_0.h) | What `record_samples` and `send_samples` both need: rings that go together, and samples that may be written over while they are read |
| [usrp_source](../software/usrp_source/README.md) | Live samples from a USRP B210 or one like it. Links to a library under the GPL, and can be removed |
| [radio_view_1_0.py](../dsp_coproc_python/radio_view_1_0.py) | The radio in a web browser: spectrum and waterfall, its settings, and what its GPS receiver says. See [its document](radio_view.md) |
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
  If somebody has tuned the radio to something else, over `--control` or in the [web browser](radio_view.md), it says where the bands are, and waits.
- **A packet is a block:** 125 µs, first 1920 samples of the first band, then 640 of the second and 1280 of the third. All begin at the same time. UHD writes each
  part right to its place in its ring.
- **Lost samples** are zeros in all three rings, for the same time. If the radio ends a packet early, only what is missing of this block is zero.
- **The samples have the time of the radio:** the filters' delay is the same for all three, so for the receiver it is a part of the clock's error.

**With the right frequency and rate:** the FPGA of the radio can also correct its oscillator before it makes the bands, with the
[model above](#samples-as-if-the-oscillator-had-been-right) in hardware. `usrp_source --channelizer --correct gps --correction-log clock.log` does that with the GPS receiver on
the board, and `--correct -0.73` with a value that is known. With `--correction-memory FILE` it begins with what GPS has measured the last time. The receiver
for navigation satellites does not need it, but other signals do. Without `--correct` nothing changes, but with `--control` it can be
[switched on and off](../software/usrp_source/README.md#switched-on-and-off-over-the-socket) at any time, also in the [web browser](radio_view.md#the-page). The
[description of the program](../software/usrp_source/README.md#as-if-the-oscillator-had-been-right) says how accurate it is, and how to get the exact time of a sample.

## Over the network

The radio needs a good view of the sky, and the receiver does not. So a small computer can stand upstairs with the radio, and only send the samples to the computer
with the receiver. `send_samples` runs beside `usrp_source`. `receive_samples` makes the same rings on the other computer, where the receiver, `record_samples` and all
others use them as if the radio were there.

**It has run on a Raspberry Pi 4 with a real radio,** over a real network of 1 Gbit/s to a PC: three bands with 8 bits, for an hour without a loss. That was 61.4 MB a second, and
the receiver was never more than 0.08 s behind. On the Raspberry Pi `usrp_source` took 86 % of one core and `send_samples` 42 %. Nobody has tried it on the KR260 yet.
On a PC, with rings that a program filled as fast as the radio does, the sender took 9 % of one core and the receiver 7 %.

Upstairs, here 192.0.2.1:

```
make -C software/usrp_source
make -C software/sample_ring
build/software/usrp_source --channelizer --gps radio.nmea --memory /dev/shm/bands --bytes 536870912 --device type=b200,fpga=b210_k7.bin &
build/software/send_samples --memory /dev/shm/bands --listen 192.0.2.1:5000 --from 192.0.2.2 /dev/shm/dsp-coproc-radio-0 /dev/shm/dsp-coproc-radio-1 /dev/shm/dsp-coproc-radio-2
```

In the basement, here 192.0.2.2, on a PC:

```
make -C software/sample_ring
while build/software/receive_samples --memory /dev/shm/bands --bytes 1073741824 192.0.2.1:5000; [ $? -eq 4 ]; do sleep 1; done
```

On the board it is `--memory /dev/dsp-coproc-bands` without `--bytes`, and the drive program then finds the rings by itself. The loop starts `receive_samples` again
when the program with the radio was started again, see below. It does not matter which side begins: each waits for the other.

- **Nothing is encrypted, and there is no password.** Whoever can read along in the network gets the samples, and samples show where the antenna is, to some metres. The
  sender only listens on the address of `--listen`, and only talks to the one of `--from`. But that is no proof: a computer in the same network can take the address of
  another one. So this is for a network at home where you trust everybody, and never for a port that can be reached from the internet. For anything else, put it into a
  tunnel, such as WireGuard.
- **What a network of 1 Gbit/s carries:** about 118 MB a second.

  | | MB a second | |
  | --- | --- | --- |
  | The three bands with 8 bits | 61 | Yes, with room to catch up after a break |
  | The three bands with 16 bits | 123 | No |
  | The wide stream with 8 bits | 123 | No |
  | The wide stream with 16 bits | 246 | No |

  A ring whose radio has up to 8 bits is sent with 8, and gets its 16 in the memory of the other side again. Any other one is sent with 16.
- **The rings upstairs are the buffer.** 512 MB hold 4.4 s of the three bands. A break of the network may take almost as long without a loss.
- **The rings in the basement** have the rates, centers, connectors and gaps of those upstairs. They begin with sample 0 when `receive_samples` begins, all at the same
  instant. Their `begin` says how many seconds that was after the first sample upstairs. The [log of the correction](../software/usrp_source/README.md#the-log-of-the-correction)
  stays upstairs, and needs this number for the time of a sample.
- **The GPS receiver on the board of the radio** writes its file upstairs. `--clock` of the drive program can use it if a copy of it grows in the basement:

  ```
  ssh 192.0.2.1 tail -n +1 -F radio.nmea > radio.nmea
  ```

### What the lines on the screen mean

Both programs write one every 10 s, or as `--report` says:

```
120 s: connected, up to 0.03 s behind, and the rings hold 4.4 s; lost by the radio 0.0020 s in 1 gaps, by the network 0.0000 s in 0 gaps; 1 connections
```

- **`120 s`:** the sender says how long it runs, the receiver how many seconds of samples its rings have got.
- **`up to 0.03 s behind`:** the most since the line before. For the sender it is what the receiver still has to get. For the receiver it is how far its rings were behind
  those upstairs, and while there is no connection, how long ago that began. As long as this stays far below what the rings upstairs hold, nothing gets lost.
- **`lost by the radio`** was never in the rings upstairs. The basement has the same gaps in its lists.
- **`lost by the network`** was there, but was written over before it could be sent. In the basement these are zeros too, and in the lists.
  Both programs also say it at once when that happens.
- **`connections`:** each one after the first is a break. The sender also counts those that it has `refused`, because they did not come from the address of `--from`.
- **`the places of 44 more gaps of the radio are not known`:** only the receiver says that, and hopefully never. The radio has lost samples in more than 256 places before
  the sender could look, or in more than 4096 while there was no connection. The zeros of the oldest of these gaps came as samples then. All gaps that are left are right,
  and the number may be too large, but not too small. The rings in the basement say it too, so `record_samples` counts these in `unlisted_gaps_of_radio`.
- **If nobody takes the lines,** because the terminal was stopped or hangs, they are dropped. The samples go on.

### When something breaks

| | What follows |
| --- | --- |
| The cable is out, the switch starts again, or one of the two programs stands still | Both sides notice it within about 2 s. The receiver tries again until it works, and says from which sample on it needs more. Nothing is lost if the rings upstairs still have it |
| This takes longer than the rings upstairs hold | What was written over is one gap. The rest is right |
| The network is too slow | The same. The sender then leaves out a quarter of the ring more, so there are a few longer gaps in place of many short ones |
| Bytes are changed on the way | Every message has a check. A wrong one is not used, and the receiver gets it again with a new connection |
| `send_samples` is started again | As with a cable that was out. If `usrp_source` has ended in this time, the receiver still gets the rest of its samples, as long as no other program has written into the memory |
| `receive_samples` is started again | It makes new rings that begin with new samples. Whoever has read the old ones has to begin again too |
| `usrp_source` ends, or is started again | The numbers of its samples begin anew, so they do not go into the old rings. `receive_samples` ends its rings, as `usrp_source` does, and itself with the code 4. `send_samples` waits for the next rings. The loop above starts `receive_samples` again |
| [Other settings](../software/usrp_source/README.md#other-settings-while-samples-come) over `usrp_source --control`, also from the [web browser](radio_view.md) | The same, because that begins new rings. Only another gain does not. If the receiver was behind, the rest of the old rings is lost. While the mode is `wide` there are no bands, and `receive_samples` waits until they are back |
| `usrp_source` was killed, and nobody starts it again | Nobody can know that it will not go on. The connection stays, and the rings stand still on both sides |
| The computer upstairs starts again | As when `usrp_source` is started again, after everything there runs |
| Somebody else connects | Has no effect on the connection that there is |

- **While there is no connection, the rings in the basement stand still.** They go on afterwards, but who reads them may not wait that long. The drive program ends with
  an error after 1 s without samples. Its next start is a warm one, as after a loss of power. `record_samples` ends after 3 s, or with `--silence 60` after a minute.
- **How they know a ring:** by the file that it is, when that was made, and the number that Linux gives to each start of a computer. Not by its name or its numbers,
  which the next one has too.
- **`receive_samples` ends** with 0 when it was stopped, with 3 if samples were lost by the network, with 4 as above, and with 1 if it could not begin. `send_samples`
  has the same codes but for 4. `--seconds` ends both after some time.
- **Start `receive_samples` only once with a memory.** The second one refuses to begin.
- **`utc` of a recording in the basement** is late by as much as `receive_samples` was behind when the recording began. That is some milliseconds, but up to what the rings
  upstairs hold if it has just come back after a break. So look at its lines first, and start `record_samples` when it is not behind.

## Recording

`record_samples` writes the rings into files, for as long as there is room. So a small computer can stand at a window with the radio, and the receiver works on the
samples later, on a PC. It needs nothing but a C compiler, and also takes the ring of the wide stream, or that of `play_samples`. The
[page of the radio](radio_view.md#recordings) can start it too, and sends the files to a browser.

**It was tried on a Raspberry Pi 4** with 2 GB, a real radio, and a file server over a network of 1 Gbit/s, for up to 70 minutes:

| | Lost |
| --- | --- |
| The three bands to the file server, 70 minutes in 7 recordings | Nothing |
| The same, twice 20 minutes, when the disks of the file server stood still for some seconds, and without the first buffer below | 3.4 s and 13.2 s by the recorder, nothing by the radio |
| Band 0 to an SD card that takes 33.9 MB/s, 150 s | Nothing |
| The three bands, and a write that takes 8 s | 4.7 s with `--buffer 0`, nothing with 384 MB |
| The same with 12 s | 2.5 s with 384 MB: together with rings of 512 MB, that is enough for 10.6 s |

- **`usrp_source` must not run on the first core there:** `taskset -c 1-3 usrp_source ...`. All interrupts of USB and of the network come to that core. When a
  file server got the files at the same time, the radio lost 0.26 s in 5 minutes without this, in 4 gaps, and nothing with it.
- **On a PC,** with three rings that a program filled in real time, it took 7 % of one core for a minute, and Linux kept no more than 160 MB of the files in
  memory.

```
make -C software/usrp_source
make -C software/sample_ring
sudo mount -t nfs -o hard SERVER:/SHARE /mnt/recordings
mkdir /mnt/recordings/window
build/software/usrp_source --channelizer --gps /mnt/recordings/window/radio.nmea --memory /dev/shm/bands --bytes 1073741824 --device type=b200,fpga=b210_k7.bin &
build/software/record_samples --memory /dev/shm/bands --seconds 600 /mnt/recordings/window /dev/shm/dsp-coproc-radio-0 /dev/shm/dsp-coproc-radio-1 /dev/shm/dsp-coproc-radio-2
kill %1
```

- **How much it is:** with 8 bits the three bands are 61.44 MB a second, 3.7 GB a minute and 221 GB an hour. That is half of what a network of 1 Gbit/s can take. The
  wide stream has 123 MB a second, which is too much for it.
- **There are two buffers,** for the time in which a file server takes nothing. The first one belongs to `record_samples` and has the format of the files: with
  8 bits, 256 MB hold 4.2 s. When it is full the samples stay in the rings, where they need twice as much: 1 GB holds 8.7 s. `/dev/shm` usually has room for
  half of the memory, so a computer with 2 GB needs a smaller `--bytes`.
- **`--buffer 400`** makes the first one 400 MB large. If not given it has 256 MB, but no more than a third of the memory that is available, and the first line
  says how much that is. With 0 it is as small as possible. It is taken at the start, and if it would need more than three quarters of what is available the
  program ends right then: what is on its way to the disk is in memory too.
- **If Linux can swap the buffer out,** the second line says so. Then it is slow just when it is needed. A larger `ulimit -l` helps, or `LimitMEMLOCK` for a
  service.
- **`--memory` is the same file for both programs.** The rings do not know which one it is. If nothing changes there when samples come, `record_samples` says so and waits.
- **Start nothing else with this memory before `record_samples` has ended.** If the program with the radio has ended or was killed, and another one begins to write there,
  the recording ends. But if both write, the wrong samples get into the files, and into no list. A second `usrp_source` does no harm while the first one has the radio.
- **First a minute, to see if the file server is fast enough.** Every 10 s a line says by how much the files were behind the rings, at most, since the line before. That
  has to stay far below what the rings and the buffer hold, which is in the line too.
- **If the files are too slow,** the oldest samples in the rings are written over before they are in a file. The radio is not disturbed by that. The program says so at once,
  also while the file server does not answer, and leaves out a quarter of the ring more. So there are a few longer gaps in place of many short ones. It ends with the code 3
  then.
- **It ends** after `--seconds`, with Ctrl+C, when the program with the radio ends or sends nothing for 3 s, or when a file does not take any more. The files
  are equally long then too, and `recording.json` says why it has ended. The code is 0 if the recording is complete, and 1 if it has stopped early. What is in
  the buffer gets into the files first, which can take a while. A second Ctrl+C does not wait for that, and then the rest is lost.
- **`--keep 1e9`** leaves 1 GB of the disk free, for example if it is the one of the system. It looks every 2 s, so it also ends if other programs have filled the disk.
  Without `--seconds` the recording is complete then.
- **When the power goes off,** the samples up to a few seconds before that can be used: `recording.json` is written again every 2 s, after its samples are on the disk.
- **`--control /dev/shm/radio-control`,** the socket of `usrp_source --control`, lets it ask the program with the radio
  [if the clock of the samples is corrected](#was-the-clock-corrected). Then `recording.json` says so, and each line too. The page always does that. In the same way
  it hears if the FPGA was saving power, and the name of the antenna. These are only in `recording.json`.
- **`hard`** in the line with `mount` is what NFS does by itself: when the server is away for a moment, the program only waits. With `soft` that is an error, and the
  recording ends.
- **An existing recording is never written over.** Other files may be in the folder, such as `radio.nmea` here.
- **Such files show where the antenna was,** to some metres. Git ignores them here.

### Using it

```
python -m dsp_coproc_python.gnss.drive_receiver_1_0 window.csv --recording record_samples /mnt/recordings/window --signals gps,galileo,b1c,b1i,glonass --clock /mnt/recordings/window/radio.nmea
```

This is the live receiver with the model of the FPGA, so it takes several times as long as the recording. `--seconds` takes only the beginning. `--clock` can be left
out, and so can all signals but `gps`. What is missing in the files is zeros, as in a ring, so the receiver treats it as it does with live samples. A wide stream goes
through a filter for each band first.

### What is in the folder

`samples-0.sc8`, `samples-1.sc8` and so on have the samples of the rings in the order of the command, and nothing else: I and Q in turns, I first. With `sc8` they are the
upper 8 of the 16 bits in the ring, with `sc16` all of them, little endian. A radio with more than 8 bits gets `sc16`, if `--format sc8` does not say otherwise.

**All files begin at the same instant,** and with a sample whose number in its ring is a multiple of 4. They are equally long in time. So rings only go together if they have such
instants, as those of the radio do. The bands that the front end of the coprocessor makes begin a part of a sample apart: there, record the wide stream.

`recording.json` describes them:

| Entry | |
| --- | --- |
| `state` | `running`: it still goes on, or the power went off. `complete`: all that was asked for. `stopped`: it has ended before that |
| `reason` | Why it has ended |
| `seconds` | How long the files are. In a `running` one they may be longer than this, and nobody knows what is in the rest |
| `utc` | When the first sample came, by the clock of the computer. [Over a network](#when-something-breaks) that can be seconds after it was taken |
| `utc_remark` | How exact that is, as far as Linux knows. A Raspberry Pi has no clock that goes on without power, so without a network this may be wrong by any amount |
| `clock_correction` | [Whether the clock of the samples was corrected](#was-the-clock-corrected). Only if the program with the radio has said it |
| `power_saving` | `true` if the FPGA of the radio was [saving power](../software/usrp_source/README.md#power-saving), which can make weak lines in the spectrum. `false` if not. The samples are the same otherwise. Not there if nobody knows, as with `clock_correction` |
| `connector` | [Where the samples came into the radio](../software/usrp_source/README.md#the-four-connectors): `A-TXRX`, `A-RX2`, `B-RX2` or `B-TXRX`. The rings say it, so it needs no `--control`. Not there if they do not, as those of `play_samples` or of an older `usrp_source`, or if they are from different connectors |
| `antenna` | The name of the antenna at this connector, such as `900_MHz`, where the `_` is for a space. Only if `usrp_source --connected` has one, and with `--control`, as `clock_correction` |
| `files` | An entry for each file, with what follows |
| `name`, `format`, `rate`, `center`, `bits` | `rate` and `center` in Hz. `bits` is what the radio had for I and for Q each |
| `begin` | The time of the first sample in seconds, as the ring counts it. It is the same for all files. Sample n of the file was taken n / `rate` seconds later. With `usrp_source --correct`, its [exact time](../software/usrp_source/README.md#the-log-of-the-correction) needs this number |
| `samples` | How many of them there are |
| `lost_by_radio` | `[first, count]` for each gap that was in the ring already, in samples of the file |
| `unlisted_gaps_of_radio` | More gaps, whose places nobody knows: the ring only keeps the last 256. Over a network, `send_samples` may have missed some too. It should be 0. If not, `record_samples` ends with the code 3 |
| `lost_by_recorder` | `[first, count]` for each piece that was written over in the ring before it was in the file. In the file these are zeros too |

There is nothing about the computer or the place in it, but for what somebody may have put into the name of the antenna.

### Was the clock corrected?

The oscillator of a radio is a bit off, and the FPGA of the radio [can correct that](../software/usrp_source/README.md#as-if-the-oscillator-had-been-right).
`recording.json` says if it did so for these samples:

```
"clock_correction": {"mode": "gps", "ppm_first": -0.7309, "ppm_last": -0.7312}
```

| | |
| --- | --- |
| `mode` | For all of the recording: `off`, `gps` (GPS measured the error of the oscillator all the time) or `fixed` (a value that somebody has given) |
| `ppm_first` | The error that was corrected when the recording began, in ppm. Negative: the oscillator is too slow. `record_samples` asks for it just before the first sample |
| `ppm_last` | The same at the end: the last answer that came before the last sample in the files. It asks once a second, so this can be a second old |
| `settled` | `false` if the correction was not right for all of the recording: GPS had not measured the oscillator yet, or the value in use was still more than 0.05 ppm away from what GPS said. That is so in the first minute of `gps` if nothing was known before. Not there otherwise |

- **These are the errors that were corrected,** and not what is left of them. In between it can have been any value: the
  [log of the correction](../software/usrp_source/README.md#the-log-of-the-correction) has all of them.
- **0 and 0 with `"settled": false`:** GPS was chosen, but there were no pulses yet. So nothing was corrected, as with `off`.
- **With `off`** there are no numbers, and all frequencies are wrong by the error of the oscillator: 0.73 ppm are 1150 Hz at 1575.42 MHz. The wide stream is always `off`,
  also if a correction was chosen for the bands.
- **If `clock_correction` is not there, nobody knows.** The recording is older than this, or was made without `--control`, or `usrp_source` is older or did not answer.
  Then the samples may be corrected or not.
- **If the first answer comes late,** `ppm_first` is that one. So it is not from the beginning then.
- **However the recording ends,** this is right for what is in the files. `record_samples` asks by itself, so it does not matter if the page or its server is gone. If the
  program with the radio is gone, its last answer counts. An answer only counts if more samples came behind it in the same rings: other settings begin new rings, and what
  is said about those is not about this recording. After a loss of power it is what was written the last time, up to a few seconds before, as with `seconds`.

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
