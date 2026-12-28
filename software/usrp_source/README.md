<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# Live samples from a USRP

`usrp_source` takes the samples of a USRP B205mini into the [ring of samples](../../docs/live_samples.md), from where the FPGA reads them.

**It has not run with a radio yet.** It compiles for the KR260 against UHD 4.6 of Ubuntu 24.04. Its tests use a stand-in for UHD, which shows
what the program does with lost samples and errors, but not how fast it is and not that UHD behaves like the stand-in.

## The license, and how to remove it

The source in this folder is ours, under the 2-Clause BSD License like the rest. But it links to UHD of Ettus Research, which is under the GPL, version 3
or later. **So the compiled program may only be passed on under the GPL.**

It is a program of its own. The others only share the ring with it, two files in memory, and have nothing from UHD. To remove the GPL from the project:

1. Delete this folder, `software/usrp_source`.
2. Delete the last paragraph of [README.md](../../README.md), and the lines about it in [live_samples.md](../../docs/live_samples.md).

Nothing else needs it: neither to compile, nor for tests or CI. What writes the ring then is `play_samples`, or a program for another radio.

## On the KR260

```
sudo apt install libuhd-dev uhd-host
sudo uhd_images_downloader -t b2xx
make -C software/usrp_source
build/software/usrp_source --memory /dev/dsp-coproc-samples
```

- **USB:** use a port of the USB controller that the SD card is not on. `lsusb -t` shows both.
- **Antenna:** the B205mini does not feed an active antenna. It needs a bias tee, and no more than -15 dBm may get into the radio.
- **Real-time priority:** UHD asks for it, and Linux allows it with `@dsp-coproc - rtprio 99` in `/etc/security/limits.d/dsp-coproc.conf`,
  after the next login. Without it samples may get lost when something else runs.
- **Gain:** every 10 seconds the program says which level the samples have. About -30 dB is right for 8 bits. `--gain` changes it.
- **B206mini:** it needs a newer UHD than Ubuntu 24.04 has.

First measure without this program what USB and the processor can do. No overflow and no dropped sample is the aim:

```
/usr/libexec/uhd/examples/benchmark_rate --args type=b200,num_recv_frames=1000,master_clock_rate=56e6 --rx_rate 56e6 --rx_otw sc8 --rx_cpu sc16 --rx_stream_args spp=4090 --duration 60
```

## How it counts

UHD gives each packet the time of its first sample, by the clock of the radio. The program takes one packet after the other, and compares this time with the
number of samples that it has. If the time is later, samples are missing: as many zeros go into the ring, and the gap gets into its list. So a sample is always
at the place of its time, also when UHD says nothing about a loss.

It ends with the state "failed" if the radio sends nothing for a second, if UHD reports an error, or if the time goes back.

## Test

`python -m unittest software/usrp_source/test_usrp_source_1_0.py`, with the stand-in for UHD in [stand_in](stand_in/uhd_1_0.c). To compile it for that:
`make -C software/usrp_source UHD=stand_in`.
