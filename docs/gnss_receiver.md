<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# GNSS receiver

The aim is to receive GPS, Galileo, BeiDou and GLONASS on L1 at the same time, with the correlators in the FPGA and the loops in
software. This is the first step: a receiver in Python and floating point, in `dsp_coproc_python/gnss`. It shows what has to be
built, and gives the numbers to compare that with. Nothing of it runs in the FPGA yet.

## Running it

```
git lfs pull --include "test_data/GPS-L1-2022-03-27_15M36.sc16" --exclude ""
python scripts/fetch_gnss_data.py --orbits 2022-03-27
python -m dsp_coproc_python.gnss.receiver_1_0 test_data/GPS-L1-2022-03-27_15M36.sc16 --rate 15.36e6 --decimation 3 --day 2022-03-27 --place 4840402 -312932 4128949
```

The second line gets two files that are not in this repository, into `build/gnss`: the codes of Galileo, which only exist as a table in
a document of the European Union with terms of its own, and the orbits of all satellites on the day of the recording. `--place` is where the
antenna is, for the errors below. The receiver itself does not use it.

## Signals

| Signal | Code | Subcarrier | Record | Pilot | Time from |
| --- | --- | --- | --- | --- | --- |
| GPS L1 C/A | 1023 chips, 1 ms | none | 1 ms | none | the subframes, every 6 s |
| Galileo E1-B and E1-C | 4092 chips, 4 ms | BOC(1,1) | 4 ms | E1-C, 25 chips of secondary code | the pages, and the secondary code within 100 ms |
| BeiDou B1C | 10230 chips, 10 ms | BOC(1,1) | 10 ms | yes, 1800 chips of secondary code | the secondary code within 18 s |

Everything that differs between them is in the table `signals_1_0.py`. The loops, the search and the correlators have no numbers of a
certain system in them. BeiDou B1I and GLONASS follow in the next step.

## Parts

| Module | What it does |
| --- | --- |
| `signals_1_0` | The table of the signals, and which correlators each one needs |
| `codes_1_0` | The codes of Galileo and BeiDou. That of GPS is in `gps_1_0` |
| `samples_1_0` | Reads a recording and lowers its sample rate |
| `search_1_0` | Finds code phase and frequency of a satellite |
| `correlator_1_0` | The sums. **This is the part that the FPGA takes over**: `Settings` goes in, one sum for each correlator comes out. The sums may come some records late |
| `tracking_1_0` | The loops of one satellite: carrier, code, secondary code, side peaks of BOC |
| `navigation_1_0` | Reads the time in the data of GPS and Galileo |
| `orbits_1_0` | Where the satellites are, from a RINEX 3 file |
| `position_1_0` | The position, with a clock for each system |
| `receiver_1_0` | All of it, for a recording |

## Results

With the 15 seconds of the [recording](../test_data/README.md), at 5.12 MSPS. The place of the antenna is known from
its owner, to the metre.

| | Satellites | Error of the mean position | Largest error of one second | Dilution |
| --- | --- | --- | --- | --- |
| GPS alone | 6 | 5.2 m | 16.8 m | 3.4 |
| All systems | 21, and one more at the start | 5.4 m | 7.0 m | 1.2 |

- PRN 11 is received well, but says that it is unhealthy. So it is not used.
- The time in the data of all satellites of Galileo is the one that the secondary code gives.
- E27 is so weak, 24 dBHz, that the loops hold it for the first 7 seconds only.

## Known limits

- A recording of at least 5 seconds, better 14, without gaps. A satellite counts until the first second in which it is lost, or in
  which its code jumps against its carrier because samples are missing, and is not looked for again.
- The antenna must not move, and the orbits come from a file and not from the signal.
- The search for Galileo and BeiDou needs the position from GPS first.
- The group delay of BeiDou B1C is only in its own message, which nobody reads yet. That of B1I takes its place, a few nanoseconds away.
- BOC(1,1) stands in for the exact subcarriers of E1 and B1C, which loses a few tenths of a dB.
- The recording has 4 MHz of real bandwidth. A wider one gives a sharper peak, and so a better position.
