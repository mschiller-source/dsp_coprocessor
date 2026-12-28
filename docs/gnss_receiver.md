<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# GNSS receiver

The aim is to receive GPS, Galileo, BeiDou and GLONASS on L1 at the same time, with the correlators in the FPGA and the loops in
software. So far there is a receiver in Python, in `dsp_coproc_python/gnss`. It works with sums in floating point, which gives the numbers to
compare with, or with the bit-exact model of the [tracking block](../ip/pkt_tracker/docs/pkt_tracker_1_0.md) that makes them in the FPGA.
The block is in the [coprocessor](../ip/dsp_coproc/docs/dsp_coproc_1_0.md), and the loops have worked with the simulated FPGA. No board yet.

## Running it

```
git lfs pull --include "test_data/GPS-L1-2022-03-27_15M36.sc16" --exclude ""
python scripts/fetch_gnss_data.py --orbits 2022-03-27
python -m dsp_coproc_python.gnss.receiver_1_0 test_data/GPS-L1-2022-03-27_15M36.sc16 --rate 15.36e6 --decimation 3 --day 2022-03-27 --place 4840402 -312932 4128949
```

The second line gets two files that are not in this repository, into `build/gnss`: the codes of Galileo, which only exist as a table in
a document of the European Union with terms of its own, and the orbits of all satellites on the day of the recording. `--place` is where the
antenna is, for the errors below. The receiver itself does not use it.

`--orbits` says where the orbits come from:

| | |
| --- | --- |
| `signal` | Only from the satellites themselves, and so the numbers for the ionosphere. The usual choice without `--day` |
| `file` | Only from the file |
| `both` | From the file for each satellite that has not sent all of its own in the recording. The usual choice with `--day` |

The file has to be of the day of the recording. As soon as a satellite has said the date, the receiver compares the two, and stops if they
are more than 4 hours apart. If none has said it, the report says that nobody could check it.

### With the tracking block

`--tracker` puts the bit-exact model of the block in the place of the floating-point sums. All that goes in and comes out is as it will be in the
FPGA: samples of 16 bits, settings in the words of the header, and whole numbers in the records.

```mermaid
flowchart LR
  samples["Samples<br/>packets of 5 ms"] --> block["pkt_tracker<br/>4 satellites in a packet"]
  loops["Loops<br/>one for each satellite"] -- "settings, 2 packets ahead" --> block
  block -- "records" --> join["Puts periods together<br/>that lie in two packets"] --> loops
```

- **A packet has a fixed length and begins anywhere in the codes,** so all satellites can share it. More than 4 need several passes over the same
  samples.
- **The phase is measured in every period of the code, and the replica is corrected once in a packet.** Within a packet the carrier runs on with
  the phase and the frequency from the header.
- **The sums come late,** by up to three packets: when those of a packet are there, the next two already have their settings. So the FPGA always
  has work, also when Linux takes a moment longer.
- **So the replica is only a forecast, and the loops know what it was.** They turn the sums of each period to where they expect the carrier after
  all periods before it. Then sums and errors are as if the replica had been corrected after every period.
- **The samples are scaled** so that their mean power is that of 2048 in 16 bits. So 16 times as much still fits.
- It takes longer than with floating point.

**With the FPGA in the place of the model:** `coprocessor_1_0` sends the packets through the block with the DMA. In the test `gps_followed` of the
[complete design](../ip/dsp_coproc/docs/dsp_coproc_1_0.md#test) the C code for the processor does that, and follows 4 satellites of GPS for 20 ms of the
recording in this repository. What it gets is the same as with the model, to the last bit. It takes 0.25 ms of the simulated time, so 4 satellites at 5.12 MSPS
are 80 times as fast as real time. The software takes no time in this simulation, so on the board it is slower.

**How long a packet is does not matter for the results.** This is satellite G27 in 8 seconds of LINKS, whose oscillator wanders by some 10 Hz in a
second, with a carrier loop of 40 Hz:

| Packet | Sums come after up to | Error of the carrier phase, RMS | Lowest lock in a second | The same if the sums were not turned |
| --- | --- | --- | --- | --- |
| None: floating point, 1 ms | 1 ms | 5.7 degrees | 0.98 | 0.98 |
| 5 ms | 15 ms | 5.7 degrees | 0.98 | 0.95 |
| 10 ms | 30 ms | 5.7 degrees | 0.98 | 0.85 |
| 20 ms | 60 ms | 5.7 degrees | 0.98 | 0.36 |
| 40 ms | 120 ms | 5.7 degrees | 0.98 | |

- **Why nothing is lost:** a wrong frequency only makes the sum of 1 ms smaller, by 0.002 dB for 10 Hz, 0.15 dB for 100 Hz and 0.9 dB for 250 Hz.
  All else is a turn that software can take back. So correlators with other frequencies in the FPGA would say nothing new.
- **Longer periods are more sensitive:** that of 10 ms of BeiDou B1C loses as much with a tenth of these frequencies. If that is ever too much, the
  block can send several sums for each period, and software could then turn each of them. That is not written yet.
- **The length is a matter of the load on the processor:** with 5 ms the 24 satellites of 6 groups take 1200 packets a second, with 20 ms 300. What
  the processor of the board can do is not measured yet.

### In C

In Python a packet of 5 ms with 4 satellites takes 1.4 ms on a laptop. So 60 signals would take four times as long as real time. The loops need most of that, but the header,
the DMA and the records alone are still too much for the processor of the board. So all that has to be done for each packet is also there in C:

- **[gnss_loops](../software/gnss_loops/gnss_loops_1_0.h):** the settings of a satellite, and the measurements out of its records.
- **[gnss_packets](../software/gnss_loops/gnss_packets_1_0.h):** takes a piece of the samples through the FPGA for all satellites, with as many packets as they need.
  The samples are in the memory of the DMA only once.
- **[dsp_dma](../software/dsp_dma/dsp_dma_1_0.h):** sends and receives packets. Any other program with many packets a second can use it too.

| For a packet with 4 satellites | Python | C |
| --- | --- | --- |
| 5 ms, the loops | 1.1 ms | |
| 5 ms, header, DMA and records | 0.36 ms | |
| 5 ms, all of it | 1.4 ms, 29 % of real time | 0.005 ms, 0.1 % |
| 20 ms, all of it | 3.3 ms, 16 % of real time | 0.016 ms, 0.08 % |

This is on a laptop, with hardware that answers at once. On the board it is not measured yet. Its processor is slower, and what Linux does for interrupts and
caches comes on top.

- **Both give the same numbers.** The tests compare each word of the headers and each measurement, for all five signals.
- **Python still opens the hardware, starts and stops the channels,** and says what is wrong when one has stopped.
- **Each packet has a number, in the tag of its header.** So a packet that the FPGA has dropped is noticed. Without it the answers behind it would go to the wrong satellites.
- **`follow_all(..., block=coprocessor.load, loops=FastFollower)`** uses all of it, with a `FastCoprocessor`. `FastFollower` alone also works with the model. The code is compiled when
  it is needed for the first time, which takes `cc`.
- **The secondary code of B1C has 1800 chips.** The search for the place in it makes 3 million products at a time, every 250 ms until it is found.

### Other recordings

With `--layout` the receiver knows how the samples are in the file, and all else that it needs: `recordings_1_0.py` has that in one table.
These recordings are not in this repository. All of these commands take the orbits from the signal:

```
python -m dsp_coproc_python.gnss.receiver_1_0 NTLab_Bands_GPS_GLONASS_L12.bin --layout ntlab
python -m dsp_coproc_python.gnss.receiver_1_0 SJTU_Beidou2-B1.dat --layout sjtu-b1
zcat LINKS_L1_10Mhz_complex_int8_20250117_184014_CLEAN_0.gz | tail -c +12000000001 | head -c 2400000000 > links_600s_120s.sc8
python -m dsp_coproc_python.gnss.receiver_1_0 links_600s_120s.sc8 --layout links --skip 0
```

| `--layout` | Recording | Source, licence | Signals |
| --- | --- | --- | --- |
| `test-data` | The one in this repository | [Zenodo 6394603](https://doi.org/10.5281/zenodo.6394603), CC BY 4.0 | GPS, Galileo, B1C |
| `ntlab` | 138 s, 53 MSPS, 2 bits, two bands. 7.3 GB | [ION sample data](https://sdr.ion.org/api-sample-data.html), none stated | GPS, GLONASS |
| `sjtu-b1` | 60 s, 25 MSPS, 4 bits. 750 MB | [ION sample data](https://sdr.ion.org/api-sample-data.html), none stated | B1I |
| `links` | 20 minutes, 10 MSPS, 8 bits for I and Q. 19 GB packed | [Zenodo 14851184](https://doi.org/10.5281/zenodo.14851184), CC BY 4.0 | GPS, Galileo, B1C |

- **The days in the descriptions of the ION recordings are wrong.** The satellites say 2017-10-16 for `ntlab` and 2017-08-28 for `sjtu-b1`.
  The report begins with what they say.
- LINKS starts at 17:40:16 UTC. The time in its name is an hour later. The third line above takes 120 seconds from second 600 on, because the
  numbers for the ionosphere come at second 644, and then only every 12.5 minutes. The receiver can also read the packed file, with `--skip`
  and `--seconds`, but each of its processes then unpacks all that comes before.
- The LINKS recording begins with a strong pulse. So without `--skip` the receiver leaves out its first second. The file from the third line
  above begins later, so there `--skip 0` keeps all of it.

### With signals made here

No recording has all four systems in it, and none says exactly where the antenna was and what time it is. So `simulation_1_0` makes the signals
of all satellites above a place, takes them through the front end and the receiver, and compares each distance with the true one:

```
python scripts/fetch_gnss_data.py --orbits 2022-03-27
python -m dsp_coproc_python.gnss.simulation_1_0 --start 2022-03-27T11:48:17 --tracker
```

```mermaid
flowchart LR
  sky["Sky<br/>61.44 MSPS around 1582.5 MHz"] --> wide["16 bits<br/>for I and Q"]
  wide --> l1["NCO, multiplier, FIR"] -- "1575.42 MHz, 15.36 MSPS" --> gps["GPS, Galileo, B1C"]
  wide --> b1["NCO, multiplier, FIR"] -- "1561.098 MHz, 5.12 MSPS" --> b1i["B1I"]
  wide --> g1["NCO, multiplier, FIR"] -- "1601.72 MHz, 10.24 MSPS" --> glonass["GLONASS"]
```

- **The signals are made from the orbits of a day,** with the data that goes with them, so the receiver finds the time and the orbits in it. With
  `--orbits signal` it gets nothing else, which needs `--seconds 40`.
- **The front end is that of the FPGA, bit for bit:** the models of `pkt_nco`, `pkt_complex_mult` and `pkt_fir`. The filters keep 90 % of each
  output rate. Their lengths differ, so each band starts at another sample of the wide stream. Sample n of all of them is of the same time, up to
  2 samples of the wide stream, and the receiver knows the rest.
- **`--start` is in GPS time.** Best is second 17 or 47 of a minute: a second later a frame of GLONASS begins, and its strings 1, 4 and 5 are
  needed for the time.
- **`--oscillator`** is by how much the oscillator of the receiver is wrong.
- **`--bits 8`** is what a radio sends over USB, and `--rate 56` its other rate, see [live samples](live_samples.md#the-radio).
- 12 seconds take about 3 minutes with 16 processes, and 6 GB of memory. With `--tracker` it takes longer.

**What this cannot show:** the receiver has the same model of the air and the same formulas for the orbits as the generator, so an error in them
cancels out. Reflections and an oscillator that wanders are not made either. All of that is in the recordings.

## Signals

| Signal | Code | Subcarrier | Record | Pilot | Time from |
| --- | --- | --- | --- | --- | --- |
| GPS L1 C/A | 1023 chips, 1 ms | none | 1 ms | none | the subframes, every 6 s |
| Galileo E1-B and E1-C | 4092 chips, 4 ms | BOC(1,1) | 4 ms | E1-C, 25 chips of secondary code | the pages, and the secondary code within 100 ms |
| BeiDou B1I | 2046 chips, 1 ms | none | 1 ms | none | the subframes, every 6 s |
| BeiDou B1C | 10230 chips, 10 ms | BOC(1,1) | 10 ms | yes, 1800 chips of secondary code | the secondary code within 18 s |
| GLONASS L1OF | 511 chips, 1 ms | none | 1 ms | none | strings 1, 4 and 5, every 30 s |

Everything that differs between them is in the table `signals_1_0.py`. The loops, the search and the correlators have no numbers of a
certain system in them.

- **A satellite may send several signals.** So tracks, residuals and all else are found under a `Key`: the name of the signal and the PRN.
- **All satellites of GLONASS have the same code,** and each one a carrier of its own. In place of the PRN they have the number of this
  frequency channel. Which satellite it is, only the data says.
- **Each system has a receiver clock of its own** in the position, and B1I another one than B1C. It is at another frequency, so it comes
  through another filter with another delay.
- **How long it takes to get an orbit from the signal:** 18 to 30 seconds for GPS and Galileo, and up to 38 for GLONASS. B1I takes up
  to a minute if one of its superframes of 12 minutes starts in between, as in SJTU, where 40 seconds are not enough. B1C is used
  with the orbits of a file or of B1I, because nobody reads its own message yet.

## Which satellites are used

- **Whoever says once that it is unhealthy is not used**, for the whole recording and with all of its signals, wherever its orbit comes
  from. One subframe, word or string that says so is enough.
- **Each second has an orbit of its own:** the valid one nearest in time. Those that the satellite has sent go before those of the file.
  Without a valid one the satellite is not used in that second.
- **A satellite that contradicts the others is left out**, for the whole recording, and the report names it. All residuals together show
  that something is wrong, but not which satellite it is, because one wrong clock moves all of them. So the receiver tries without each
  one, and then without each two, and takes those without which the rest fits.
- **A residual is too large** from 25 m on, and 2 m more for each time that the air is as thick as straight up: 29 m at an elevation of 30
  degrees, 48 m at 5. It is the median of 10 seconds. All of them together are too large if they are usually half of that. In all
  recordings here the good satellites stay below 60 % of these limits, and below 85 % with a part of the satellites picked at random.
- **That needs satellites to spare.** With one more than necessary the receiver usually sees that something is wrong, and warns, but cannot
  say what. Without any it sees nothing, and the report says that. Two satellites that are the only ones of their system and contradict each
  other are both left out.
- **A position** that is not between 1 km below the ellipsoid and 10 km above it is not given.
- **Satellites that the file does not have** are looked for all the same if they send orbits, and if the recording has the 18 seconds
  that this takes at least. If not, the report names them.

## Parts

| Module | What it does |
| --- | --- |
| `signals_1_0` | The table of the signals, and which correlators each one needs |
| `codes_1_0` | The codes of Galileo and BeiDou. That of GPS is in `gps_1_0` |
| `samples_1_0` | Reads a recording, moves its frequency and lowers its sample rate: all of it at once, or piece by piece if it is long |
| `search_1_0` | Finds code phase and frequency of a satellite |
| `correlator_1_0` | The sums. **This is the part that the FPGA takes over**: `Settings` goes in, one sum for each correlator comes out. The sums may come some records late |
| `packets_1_0` | The same with whole packets of samples, each for up to 4 satellites, and with the model of the tracking block |
| `coprocessor_1_0` | The tracking block in the FPGA in the place of its model: `Coprocessor` in Python, one packet at a time, and `FastCoprocessor` in C |
| `loops_1_0` | The loops in C in the place of those in Python |
| `tracking_1_0` | The loops of one satellite: carrier, code, secondary code, side peaks of BOC |
| `navigation_1_0` | What a decoder gives: a `Message` with times, orbits, the ionosphere, the week and the health |
| `lnav_1_0`, `inav_1_0`, `d1_1_0` | The decoders of GPS, Galileo and BeiDou B1I: time, orbit, clock, group delay, health and week. That of GPS also has the ionosphere |
| `glonass_1_0` | The decoder of GLONASS, and its orbits, which are a position and a speed to integrate from |
| `orbits_1_0` | Where the satellites are, from the signal or from a RINEX 3 file. All else only knows the protocol `Orbit` |
| `position_1_0` | The position, with a clock for each system, and which residuals are too large. It applies the group delay of each signal |
| `receiver_1_0` | All of it, for a recording, or for several bands of one that begin at the same moment |
| `recordings_1_0` | How the samples are in the recordings above |
| `signal_generator_1_0` | Makes the signals of all satellites above a place as one stream of samples |
| `lnav_sender_1_0`, `inav_sender_1_0`, `d1_sender_1_0`, `glonass_sender_1_0` | The data that goes with an orbit: the reverse of the decoders, with tables of their own |
| `front_end_1_0` | From the wide stream to one stream for each band, with the models of the blocks |
| `simulation_1_0` | All of these together, and what the receiver has wrong |

## Results

All errors are against the published place of the antenna, in one-second positions.

### Orbits from a file

With the 15 seconds of the [recording](../test_data/README.md), at 5.12 MSPS. The place of the antenna is known from
its owner, to the metre.

| | Satellites | Error of the mean position | Largest error of one second | Dilution |
| --- | --- | --- | --- | --- |
| GPS alone | 6 | 5.2 m | 16.8 m | 3.4 |
| All systems | 21, and one more at the start | 5.4 m | 7.0 m | 1.2 |

- PRN 11 is received well, but says that it is unhealthy. So it is not used.
- The time in the data of all satellites of Galileo is the one that the secondary code gives.
- E27 is so weak, 24 dBHz, that the loops hold it for the first 7 seconds only.

### Orbits only from the signal

| Recording | Satellites | Error of the mean position | Largest error of one second | Dilution |
| --- | --- | --- | --- | --- |
| NTLab, 138 s: GPS alone | 11 | 2.1 m | 8.1 m | 1.2 |
| NTLab: GLONASS alone | 8 | 4.9 m | 19.6 m | 1.9 |
| NTLab: both | 19 | 2.2 m | 11.6 m | 1.0 |
| SJTU, 60 s: BeiDou B1I | 4 | 5.0 m | 8.1 m | 10.2 |

- Four satellites have no residuals, so nothing shows if one of them is wrong, and with that dilution the 5 m of SJTU are partly luck.
- The satellite of GLONASS on channel -7 is 8 m away from the others. It is only 17 degrees high. One recording cannot say if that is the
  reason, or a delay of the front end at that frequency.

**LINKS**, 120 s from second 600 on. The place of its antenna is not published, so there is no error, only how well the results agree:

| | Satellites | Position | Scatter | Dilution |
| --- | --- | --- | --- | --- |
| GPS alone | 10 | 45.065390, 7.659320 degrees, 302.3 m | 2.2 m | 1.3 |
| Galileo alone | 7 | 45.065406, 7.659266 degrees, 307.9 m | 1.8 m | 1.5 |
| Both | 17 | 45.065387, 7.659307 degrees, 303.9 m | 1.6 m | 1.0 |
| For comparison the first 60 s of it with a file: GPS, Galileo and B1C | 25 | 45.065395, 7.659334 degrees, 310.9 m | 1.0 m | 0.9 |

- GPS and Galileo are 7 m apart, and so is the last line from the one before, nearly all of it height. The file has older numbers for the
  ionosphere than the satellites sent.
- E13, E21 and G15 are only 3 to 5 degrees high, and have the largest residuals, 9 to 21 m.
- Without a file all 36 PRNs of Galileo had to be looked for. The search found nine, and the loops held all nine of them. Two say that they
  are unhealthy.

The decoded orbits of GPS and Galileo in LINKS, of BeiDou in SJTU and of GLONASS in NTLab are the same as in the broadcast files of those days.

### With the model of the tracking block

The same recordings with `--tracker`, next to the results in floating point from above. All satellites together:

| Recording | Satellites: floating point | Model | Error of the mean position: floating point | Model | Largest error of one second: floating point | Model |
| --- | --- | --- | --- | --- | --- | --- |
| The one in this repository | 22 | 22 | 5.4 m | 5.5 m | 7.0 m | 7.1 m |
| NTLab | 19 | 19 | 2.2 m | 2.2 m | 11.6 m | 11.6 m |
| SJTU | 4 | 4 | 5.0 m | 5.0 m | 8.1 m | 8.0 m |
| LINKS | 17 | 17 | not known | not known | scatter 1.6 m | scatter 1.6 m |

- C/N0 is the same to 0.1 dB, and the residuals of the satellites to 0.1 m. So whole numbers, packets of 5 ms and late sums lose nothing.
- LINKS gives the same position to 0.1 m, although its oscillator wanders.
- The weak satellites are held as in floating point as well: C33 with 25 dBHz, C26 and C34 with 28, and E27 with 24 for the same 7 seconds.

### With signals made here

All four systems at once, 12 seconds from 2022-03-27 11:48:17 on, at 40 degrees north and 3.7 degrees west. The front end and the tracking block are
both the bit-exact models:

| | Satellites: sent | Used | Error of the mean position | Largest error of one second | Dilution | Error of the clock |
| --- | --- | --- | --- | --- | --- | --- |
| GPS | 9 | 9 | 0.6 m | 1.5 m | 1.7 | -0.4 ns |
| Galileo | 8 | 8 | 0.5 m | 0.9 m | 2.1 | -0.1 ns |
| BeiDou B1C | 7 | 7 | 0.3 m | 0.8 m | 2.1 | 0.2 ns |
| BeiDou B1I | 11 | 11 | 0.2 m | 0.4 m | 1.6 | 0.1 ns |
| GLONASS | 6 | 6 | 1.7 m | 5.9 m | 3.7 | 1.7 ns |
| All | 41 | 41 | 0.2 m | 0.4 m | 0.8 | |

The same place for 40 seconds, without a file, so all orbits, clocks and the numbers for the ionosphere come from the signals, and with an oscillator that
is wrong by 2e-7. Here with the sums in floating point:

| | Satellites: sent | Used | Error of the mean position | Largest error of one second | Error of the clock |
| --- | --- | --- | --- | --- | --- |
| GPS | 9 | 9 | 0.2 m | 1.3 m | -0.2 ns |
| Galileo | 8 | 8 | 0.1 m | 2.3 m | -0.1 ns |
| BeiDou B1I | 11 | 11 | 0.1 m | 0.6 m | -0.1 ns |
| GLONASS | 6 | 6 | 0.6 m | 3.7 m | 0.0 ns |
| All | 34 | 34 | 0.1 m | 0.6 m | |

B1C was not looked for in this run, because the receiver did not have the orbits yet when its turn came. Now it comes last. With GPS, B1I and B1C
alone all 7 satellites of B1C are used, 0.1 m off, with the orbits that B1I has sent.

- **Each distance is right to better than 1 m,** but for two satellites of GLONASS with 1.1 and 1.6 m. Its chips are twice as long as those of GPS.
- **The three bands fit together in time:** the clocks of all systems agree to about 2 ns, although their filters are 2 to 6 microseconds long.
- **Where power gets lost is known to 0.1 dB:**

| | GPS | Galileo | BeiDou B1C | BeiDou B1I |
| --- | --- | --- | --- | --- |
| The loops only follow the pilot, and only its part with BOC(1,1) | | 3.4 dB | 1.8 dB | |
| The filter takes off the edges of the chips. This counts twice, because the replica still has them | 0.1 dB | 0.3 dB | 0.3 dB | 0.8 dB |
| Noise from the other satellites at the same frequency | 0.6 dB | 0.5 dB | 0.5 dB | 0.3 dB |
| Calculated | 0.7 dB | 4.2 dB | 2.6 dB | 1.1 dB |
| Measured, mean of the satellites | 0.7 dB | 4.3 dB | 2.7 dB | 1.1 dB |

## Known limits

- A recording of at least 5 seconds, better 14, without gaps. A satellite counts until the first second in which it is lost, or in
  which its code jumps against its carrier because samples are missing, and is not looked for again.
  Without a file 40 seconds, better 60.
- The antenna must not move, and has to be within 10 km of the surface.
- A satellite that is only a little wrong is not found out. With the 22 satellites of the recording here and one clock made wrong by 30 m
  none was, and the position moved by up to 23 m; with 60 m all were. With only the 6 of GPS a clock that was wrong by 100 m was noticed
  for 5 of them, and for the other one the position moved by 270 m. If two of so few are wrong, the receiver may leave out a good one.
- With few satellites there may be one that the others cannot check, although there are some to spare: if it is wrong, the position moves
  with it, and the residuals stay small. Nothing in the report shows that. In 300 made-up skies with 6 satellites of GLONASS and one of them
  wrong by 5 km, 5 positions were wrong by up to 17 km without a warning. With 6 of GPS or 7 of Galileo there were none.
- A satellite that the file does not have is not looked for in a recording of less than 18 seconds.
- The first signal, usually GPS, has to be enough for a position. The search for the others starts from there.
- An oscillator that wanders, like that of LINKS, needs a carrier loop of 40 Hz in place of 12. The table of the recordings says so, the
  receiver does not find out by itself.
- The stationary satellites of BeiDou, C01 to C05 and C59 to C63, are not used. They send other data, and their orbits have other formulas.
- The model of the ionosphere is that of GPS. The numbers that BeiDou and Galileo send for models of their own are not used, so B1I alone
  corrects next to nothing.
- B1I together with other signals has only been tried with made-up signals.
- Leap seconds are fixed at the 18 since 2017, for GLONASS. Its channels have no correction for different delays in the front end.
- The group delay of BeiDou B1C is only in its own message, which nobody reads yet. That of B1I takes its place, a few nanoseconds away.
- BOC(1,1) stands in for the exact subcarriers of E1 and B1C, which loses 0.4 dB of E1 and 0.6 dB of the pilot of B1C.
- The recording has 4 MHz of real bandwidth. A wider one gives a sharper peak, and so a better position.
