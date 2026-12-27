<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# Test data

Recordings of the L1 band with GPS, Galileo and BeiDou, at 15.36 MSPS and centred on 1575.42 MHz. Each sample is I and Q, 16 bits each, signed, little endian.

| File | Length | Size | |
| --- | --- | --- | --- |
| `GPS-L1-2022-03-27_15M36_1s.sc16` | 1 second, 15,360,000 samples | 61 MB | The tests of the complete design use it |
| `GPS-L1-2022-03-27_15M36.sc16` | 15 seconds, 230,400,000 samples | 922 MB | The other file is its first second. Only `test_recording` of the [GNSS receiver](../docs/gnss_receiver.md) uses this one. Without it, as in CI, that test is skipped |

They are in Git LFS: run `git lfs pull` if the first file has only a few lines of text. The long one is not part of that,
because of its size. This gets it:

```
git lfs pull --include "test_data/GPS-L1-2022-03-27_15M36.sc16" --exclude ""
```

## Source

Both are made from [Recording of GPS L1 signals](https://doi.org/10.5281/zenodo.6394603) by Daniel Estévez, 2022, and licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), as the original is. The BSD licence of this repository does not
apply to them.

Changes to the original: resampled from 4 to 15.36 MSPS, and noise added. The short file is the start of the long one.

## Satellites

What is in the first second, with the frequency next to the centre and the strength in 1 ms. The tests use PRN 12, 32, 11 and 31, and expect that
PRN 3 is not there:

| Satellite | Carrier | Signal to noise ratio |
| --- | --- | --- |
| PRN 12 | -240 Hz | 17 dB |
| PRN 32 | +920 Hz | 16 dB |
| PRN 11 | +2339 Hz | 16 dB |
| PRN 31 | +4989 Hz | 15 dB |
| PRN 25 | +1653 Hz | 16 dB |
| PRN 22 | +2555 Hz | 14 dB |
| PRN 2 | +1708 Hz | 9 dB, too weak for one code period |

## gnss_measured.json

What the [GNSS receiver](../docs/gnss_receiver.md) measured in the long recording: when each satellite sent what arrived 10 seconds after
the start, and some of their messages as received. Its unit tests use it. The orbits in it are from the file of all broadcast
messages of that day, by the [International GNSS Service](https://igs.org).
