<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# Live samples from a USRP

`usrp_source` takes the samples of a USRP B210, or of a radio like it, into the [ring of samples](../../docs/live_samples.md), from where the FPGA reads them.

| | What comes over USB | Rings |
| --- | --- | --- |
| Without an option | All 61.44 MSPS, as the radio has them | One, for the front end of the coprocessor |
| `--channelizer` | The three bands that a GNSS receiver needs, 30.72 MSPS together | One for each band, for the receiver |

It compiles against UHD 4.6 of Ubuntu 24.04. Its tests use a stand-in for UHD, which shows what the program does with lost samples and errors.

**With a real radio** it has run on a PC and on a Raspberry Pi 4, but not on the KR260 yet. The radio is a B210 with a Kintex-7 in place of the FPGA of Ettus.
On the PC, the signals were Wi-Fi and Bluetooth at 2.4 GHz, from an antenna that takes in very little:

| | Result |
| --- | --- |
| The wide stream, 61.44 MSPS with 16 bits | No sample lost in 14 s, also with the image that has the channelizer |
| The three bands, 16 bits, and the GPS receiver on the board at the same time | No sample lost in 10 minutes |
| Strength of the bands next to the wide stream | +6.3, +12.1 and +6.0 dB. It should be +6.0, +12.0 and +6.0 |
| Bluetooth LE, packets with the right checksum | 18 in 20 s in band 0, 12 in 25 s in band 1, 16 in 20 s in band 2. About a third of those that it found |
| The GPS receiver on the board | The right time at once, a position after 10 minutes in a bad place, and an oscillator that is 0.72 to 0.75 ppm too slow |

On the Raspberry Pi 4, with 8 bits:

| | Result |
| --- | --- |
| The three bands, and `send_samples` over a real network of 1 Gbit/s to a PC | No sample lost in an hour. 61.4 MB a second, and never more than 0.08 s behind. This program takes 86 % of a core, and `send_samples` 42 % |
| [Other settings while samples come](#other-settings-while-samples-come) | The new samples are there after 0.12 to 0.21 s, also after a change between the bands and the wide stream |
| The wide stream, with [the page in a browser](../../docs/radio_view.md) | 3 gaps of 33 to 89 ms in 3 minutes |
| [The satellites](#the-gps-receiver-on-the-board-of-the-radio) | GPS, Galileo, BeiDou and GLONASS, up to 32 of them used |
| `benchmark_rate` of UHD with `recv_frame_size=8176` | No sample lost in 4 s, with up to 61.44 MSPS with 8 bits, and up to 30.72 MSPS with 16 |
| The same with `recv_frame_size=12264` or `16360` | Its USB chip loses 70 to 90 % of the samples |

Not tried yet: signals of navigation satellites in the samples, and more than an hour without a break.

## The license, and how to remove it

The source in this folder is ours, under the 2-Clause BSD License like the rest. But it links to UHD of Ettus Research, which is under the GPL, version 3
or later. **So the compiled program may only be passed on under the GPL.**

It is a program of its own. The others only share the ring with it, two files in memory, and have nothing from UHD. To remove the GPL from the project:

1. Delete this folder, `software/usrp_source`.
2. Delete the last paragraph of [README.md](../../README.md), and the lines about it in [live_samples.md](../../docs/live_samples.md) and
   [radio_view.md](../../docs/radio_view.md).

Nothing else needs it: neither to compile, nor for tests or CI. What writes the ring then is `play_samples`, or a program for another radio. The view in a web browser
works with any program that makes such rings, and tunes any that has [such a socket](#other-settings-while-samples-come).

## On the KR260

```
sudo apt install g++ libuhd-dev libboost-dev uhd-host
sudo uhd_images_downloader -t b2xx
make -C software/usrp_source
build/software/usrp_source --memory /dev/dsp-coproc-samples
```

- **USB:** use a port of the USB controller that the SD card is not on. `lsusb -t` shows both.
- **Antenna:** a B210 does not feed an active antenna. It needs a bias tee, and no more than -15 dBm may get into the radio. A radio that is only like it may be different.
- **Real-time priority:** UHD asks for it, and Linux allows it with `@dsp-coproc - rtprio 99` in `/etc/security/limits.d/dsp-coproc.conf`,
  after the next login. Without it samples may get lost when something else runs.
- **Gain:** every 10 seconds the program says which level the samples have. About -30 dB is right for 8 bits. `--gain` changes it.
- **A radio with another FPGA** than the B210 of Ettus needs its own image. UHD loads it when the program begins:
  `--device type=b200,fpga=b210_k7.bin`.
- **`recv_frame_size`** is the longest packet over USB, in bytes. The program takes 8176 for 8 bits, because the USB chip of a Raspberry Pi 4 loses most samples with more.
  A block of the bands with 8 bits has 7680 bytes and fits, and so do 4080 samples of the wide stream. With 12 or 16 bits a block does not fit, so there it takes 16360.
  What `--device` says counts more: the wide stream with 16 bits on a Raspberry Pi 4 is `--device type=b200,recv_frame_size=8176 --format sc16 --rate 30.72e6`.
- **`num_recv_frames`** is 1000 if `--device` does not say it: 0.07 s of the wide stream, or 0.13 s of the bands.

First measure without this program what USB and the processor can do. No overflow and no dropped sample is the aim:

```
/usr/libexec/uhd/examples/benchmark_rate --args type=b200,num_recv_frames=1000,recv_frame_size=8176,master_clock_rate=61.44e6 --rx_rate 61.44e6 --rx_otw sc8 --rx_cpu sc16 --rx_stream_args spp=4080 --duration 60
```

## With the channelizer

```
build/software/usrp_source --channelizer --memory /dev/dsp-coproc-bands --device type=b200,fpga=b210_k7.bin
```

The image needs the [channelizer](../../ip/channelizer/docs/channelizer_1_0.md) with its registers. The program finds out if it has them, sets the frequencies of the
bands from where the radio really is, and switches it on before the stream begins. The image starts with it switched off, so everything else works as with an ordinary B210.

Every 10 seconds the program says the level of each band, and if samples were too large for its filter.

## Other settings while samples come

With `--control` other programs can tune the radio, and change between the bands and the wide stream. The [view in a web browser](../../docs/radio_view.md) does that.

```
build/software/usrp_source --channelizer --memory /dev/shm/bands --bytes 536870912 --control /dev/shm/radio-control --device type=b200,fpga=b210_k7.bin &
python3 -c 'import socket, sys; s = socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(sys.argv[2].encode() + b"\n"); print(s.makefile().readline())' \
    /dev/shm/radio-control "set center=2.44e9 gain=60"
```

It is a Unix socket (a stream), only for programs on the same computer and of the same user. Each line gets one line as an answer, and more can follow on the same
connection. A line has at most 1000 bytes with its end, `\n`.

| Line | Answer |
| --- | --- |
| `state` | `ok mode=bands center=1582500000 rate=61440000 gain=50 least_gain=0 most_gain=76 least_center=50000000 most_center=6000000000 bits=8 antenna=RX2 band0=1575420000 band1=1561098000 band2=1601718750 number=1 busy=0` |
| `set KEY=VALUE`, and more of them | The same with the new settings, as soon as samples come with them. Or `error` and why, and then all is as before |
| Anything else | `error` and why |

- **Keys of `set`:** `mode` (`bands` or `wide`), `center`, `band0`, `band1` and `band2` (the center of each band) in Hz, and `gain` in dB. All of a line happen together, or none.
- **The bands move with `center`,** but for those that are in the same line. A band has to be inside the wide stream: at most 23.04, 28.16 and 25.6 MHz from the center.
- **`number`** counts how often there were new rings, and `busy=1` says that a change is on its way. In the mode `wide`, the bands are where they would be.
- **The gain changes at once,** and the samples go on. So do the bands while the mode is `wide`, and what is as asked for already changes nothing.
- **Anything else begins new rings.** The stream stops, the old rings end, and new ones with the same names begin with sample 0, some tenths of a second later. For all that read
  them it is as if this program was started again. The radio stays open, and `--seconds`, the lines on the screen and the file of `--gps` go on.
- **If the radio refuses the new settings,** the program opens it again and gives it the old ones, also in new rings. That takes some seconds more. Without opening it again, the
  receiver in the radio could stay off after a frequency that did not work, and nothing would say so. If this does not work either, the program ends as after any other error of
  the radio.
- **Only one change at a time.** The next one waits for it, also if it is from somebody else. `state` never waits.
- **A program that says nothing, or does not read its answers,** disturbs nobody. There can be 16 connections. Then a new one takes the place of the one that was silent for the
  longest time.
- **The mode `bands` needs** 61.44 MSPS and the channelizer in the FPGA, also here.

The socket is removed at the end. If a program was killed, the next one replaces it.

## On a Raspberry Pi 4

```
taskset -c 1-3 build/software/usrp_source --channelizer --memory /dev/shm/bands --bytes 536870912 --device type=b200,fpga=b210_k7.bin
```

**Keep it off the first core.** All interrupts of USB and of the network come to that one, and the thread that takes the samples from USB must not wait for them. While a
file server got the samples too, the radio lost some in 4 places in 5 minutes without `taskset`, and none with it. Another thread with a real-time priority did not help. The
KR260 has four cores too, so try the same there.

## The GPS receiver on the board of the radio

Some radios have one, here a u-blox MAX-M10S. It cannot correct the oscillator of the radio, but the FPGA can measure how wrong it is. The program writes
both down while it takes samples, if it is asked to:

```
build/software/usrp_source --channelizer --gps drive.nmea --memory /dev/dsp-coproc-bands --device type=b200,fpga=b210_k7.bin
```

- **What is in the file:** the NMEA sentences of the receiver as they come, twice a second, and every 10 seconds one about the oscillator:
  `$PDSPC,123519.00,-0.6640,10*6D` says that at 12:35:19 UTC it was 0.664 ppm too slow. The other programs read it with
  [nmea_1_0.py](../../dsp_coproc_python/gnss/nmea_1_0.py), and most programs for maps can too.
- **The satellites that it hears** are there every 2 seconds, in the usual sentences GSV and GSA of NMEA 4.11. The receiver does not send them by itself. The program asks it with
  a message of u-blox, UBX-NAV-SAT, and makes the sentences out of the answer. GSA has no DOPs, and the signal of BeiDou is given as unknown, because the answer has neither.
  The program only asks if the FPGA has reached the receiver before and nothing else drives that pin. If it cannot ask, or gets no answer, only these sentences are missing.
- **It has your position in it.** Git ignores `*.nmea` here. What the program says on the screen has no position.
- **What it is for:** a [reference](../../docs/live_samples.md#next-to-another-receiver) for our own positions, and a shorter first search.
- **Nothing depends on it.** Without an antenna, or when the receiver says nothing, the samples come as always. The line every 10 seconds then ends with
  `GPS: no position` or `GPS: silent`. While the disk is
  full, the sentences are missing in the file. If the FPGA does not answer any more, the file ends. The samples themselves are never changed.
- **It needs its own antenna and time:** about 5 minutes under the open sky after the radio was switched on, because it has no battery.
- **It needs registers in the FPGA** that the B210 of Ettus does not have, with the bytes from the receiver and the measured clock. The program ends at once if
  they are missing. It reads them itself, because UHD only finds a GPS receiver if that has already been set up when UHD begins.

A thread of its own does this, without real-time priority, so an SD card that takes long to write does not hold the samples up.

## Without a KR260, on a PC

A radio can be tested with a PC that has USB 3, and without an antenna for navigation satellites: 2.4 GHz is full of Wi-Fi and Bluetooth. The
[Dockerfile](Dockerfile) has UHD and all that is needed.

```
echo 1000 | sudo tee /sys/module/usbcore/parameters/usbfs_memory_mb     # 16 MB are not enough for the buffers of UHD
docker build -t dsp-coproc-radio software/usrp_source
docker run -d --name radio --init --network host -v /dev/bus/usb:/dev/bus/usb -v /run/udev:/run/udev:ro --device-cgroup-rule "c 189:* rmw" \
    --cap-add SYS_NICE --ulimit rtprio=99 --shm-size 4g -v "$PWD:/work" dsp-coproc-radio
docker exec -it radio bash
make -C software/usrp_source
```

The radio gets another number at the USB port when UHD loads its firmware. The network of the host and `/run/udev` are there so that UHD finds it again.

First the wide stream, in a ring of 1 GB. In another terminal, how strong the samples are at each frequency:

```
build/software/usrp_source --center 2.44e9 --format sc16 --memory /dev/shm/samples --bytes 1073741824
python3 -m dsp_coproc_python.radio_check_1_0 spectrum /dev/shm/dsp-coproc-samples /dev/shm/samples --save wide.npz
```

Then the bands of the channelizer, which move with `--center`. `compare` shows if each has what the wide stream has at its frequencies, 6, 12 and 6 dB stronger:

```
build/software/usrp_source --channelizer --center 2.44e9 --format sc16 --memory /dev/shm/bands --bytes 1073741824
for n in 0 1 2; do python3 -m dsp_coproc_python.radio_check_1_0 spectrum /dev/shm/dsp-coproc-radio-$n /dev/shm/bands --save band$n.npz; done
python3 -m dsp_coproc_python.radio_check_1_0 compare wide.npz band0.npz band1.npz band2.npz
```

And the advertising packets of Bluetooth LE. They have a checksum, which is only right if the frequency, the rate and the order of the samples are. With these
centers, channel 38 at 2426 MHz is in the middle of band 0, 1 or 2: `--center` 2433.08e6, 2447.402e6 or 2406.78125e6.

```
python3 -m dsp_coproc_python.radio_check_1_0 bluetooth /dev/shm/dsp-coproc-radio-0 /dev/shm/bands --channel 38 --seconds 5
```

It counts the packets of all devices around, and keeps nothing of them.

## How it counts

UHD gives each packet the time of its first sample, by the clock of the radio. The program takes one packet after the other, and compares this time with the
number of samples that it has. If the time is later, samples are missing: as many zeros go into the ring, and the gap gets into its list. So a sample is always
at the place of its time, also when UHD says nothing about a loss.

It ends with the state "failed" if the radio sends nothing for a second, if UHD reports an error, or if the time goes back.

## Test

`python -m unittest software/usrp_source/test_usrp_source_1_0.py`, and the same with `test_control_1_0.py` for the settings that change and `test_satellites_1_0.py`
for the satellites. `test_view_1_0.py` runs the program together with the [view in a web browser](../../docs/radio_view.md). They use the stand-in for UHD in
[stand_in](stand_in/uhd_1_0.cpp), which can also be a radio with a GPS receiver, or one that receives a carrier. To compile it for that:
`make -C software/usrp_source UHD=stand_in`.
