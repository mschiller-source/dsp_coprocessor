<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# Test data

Recordings that tests of the complete design use. They are in Git LFS: run `git lfs pull` if a file has only a few lines of text.

## GPS-L1-2022-03-27_15M36_1s.sc16

One second of GPS L1 C/A signals: 15,360,000 complex samples at 15.36 MSPS, centred on 1575.42 MHz. Each sample is I and Q, 16 bits
each, signed, little endian.

It is made from [Recording of GPS L1 signals](https://doi.org/10.5281/zenodo.6394603) by Daniel Estévez, 2022, and licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), as the original is. The BSD licence of this repository does not
apply to it.

Changes to the original: resampled from 4 to 15.36 MSPS, noise added, and cut to the first second.

What is in it, with the frequency next to the centre and the strength in 1 ms. The tests use PRN 12, 32, 11 and 31, and expect that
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
