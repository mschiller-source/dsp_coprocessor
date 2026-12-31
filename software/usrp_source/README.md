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

1. Delete this folder, `software/usrp_source`. The programs that read its files, `nmea_1_0.py` and `clock_log_1_0.py`, have nothing from UHD and can stay.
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

**The memory:** `--bytes` in `/dev/shm` must fit into the room there, and the program says so if it does not. In a container of Docker that is 64 MB if nothing else was
said, so give it `--shm-size`.

Every 10 seconds the program says the level of each band, and if samples were too large for its filter. If the terminal stands still, for example because ssh has lost
the network, the samples go on. Then the oldest lines are left out, and one says how many.

## Other settings while samples come

With `--control` other programs can tune the radio, and change between the bands and the wide stream. The [view in a web browser](../../docs/radio_view.md) does that.

```
build/software/usrp_source --channelizer --memory /dev/shm/bands --bytes 536870912 --control /dev/shm/radio-control --device type=b200,fpga=b210_k7.bin &
python3 -c 'import socket, sys; s = socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(sys.argv[2].encode() + b"\n"); print(s.makefile().readline())' \
    /dev/shm/radio-control "set center=2.44e9 gain=60"
```

It is a Unix socket (a stream), only for programs on the same computer and of the same user. Each line gets one line as an answer, and more can follow on the same
connection. A line to it has at most 1000 bytes with its end, `\n`. An answer can be longer: the one to `version` has up to 3200.

| Line | Answer |
| --- | --- |
| `state` | `ok mode=bands center=1582500000 rate=61440000 gain=50 least_gain=0 most_gain=76 least_center=50000000 most_center=6000000000 bits=8 antenna=RX2 band0=1575420000 band1=1561098000 band2=1601718750 correct=gps correct_there=1 ppm=-0.73 gear=slow gps_seconds=120 known_ppm=-0.73 known_seconds=120 power_saving=off power_saving_there=1 connector=A-RX2 connectors=A-TXRX,A-RX2,B-RX2,B-TXRX bands_on_b_there=1 connected=A-RX2:GNSS:30 number=1 busy=0` |
| `set KEY=VALUE`, and more of them | The same with the new settings, as soon as samples come with them. Or `error` and why, and then all is as before |
| `sensors` | `ok opened=1 radio_there=1 radio=38.50 radio_age=2.1 fpga_there=1 fpga=47.23 ...`: [how warm the radio is](#how-warm-the-radio-is-and-which-image-it-has), and the voltages in its FPGA |
| `version` | `ok there=1 date=07ea1c0c time=100c2238 ... text=v1.2.3%0A...`: which image the FPGA of the radio has, see there |
| Anything else | `error` and why |

- **Keys of `set`:** `mode` (`bands` or `wide`), `center`, `band0`, `band1` and `band2` (the center of each band) in Hz, `gain` in dB,
  [`connector`](#the-four-connectors), `correct` and `ppm` for the [correction of the clock](#switched-on-and-off-over-the-socket), and [`power_saving`](#power-saving).
  All of a line happen together, or none.
- **The bands move with `center`,** but for those that are in the same line. A band has to be inside the wide stream: at most 23.04, 28.16 and 25.6 MHz from the center.
- **`number`** counts how often there were new rings, and `busy=1` says that a change is on its way. In the mode `wide`, the bands are where they would be.
- **The gain changes at once,** and the samples go on. So do the bands, `correct` and `ppm` while the mode is `wide`, and what is as asked for already changes nothing.
- **Anything else begins new rings.** The stream stops, the old rings end, and new ones with the same names begin with sample 0, some tenths of a second later. For
  all that read them it is as if this program was started again, and the [correction of the clock](#as-if-the-oscillator-had-been-right) begins anew too. The radio
  stays open, and `--seconds`, the lines on the screen and the file of `--gps` go on.
- **If the radio refuses the new settings,** the program opens it again and gives it the old ones, also in new rings. That takes some seconds more. Without opening it again, the
  receiver in the radio could stay off after a frequency that did not work, and nothing would say so. If this does not work either, the program ends as after any other error of
  the radio.
- **Only one change at a time.** The next one waits for it, also if it is from somebody else. `state`, `sensors` and `version` do not wait for it. Only the look for the
  correction, power saving and the bands of RF B, up to five registers of the FPGA, comes before everybody's next answer.
- **A program that says nothing, or does not read its answers,** disturbs nobody. There can be 16 connections. Then a new one takes the place of the one that was silent for the
  longest time.
- **The mode `bands` needs** 61.44 MSPS and the channelizer in the FPGA, also here.

The socket is removed at the end. If a program was killed, the next one replaces it.

## The four connectors

A B210 has two sides, RF A and RF B, with two connectors each that can receive. The samples come from one of the four at a time. So there can be antennas for several
frequencies, and nobody has to change the plugs:

```
build/software/usrp_source --channelizer --antenna A-RX2 --gain 30 --connected A-RX2=GNSS:30 --connected B-RX2=900_MHz:60 --memory /dev/shm/bands \
    --bytes 536870912 --control /dev/shm/radio-control --device type=b200,fpga=b210_k7.bin
```

| Name | On the front | For UHD |
| --- | --- | --- |
| `A-TXRX` | RF A, TX/RX | Channel 0, `TX/RX` |
| `A-RX2` | RF A, RX2 | Channel 0, `RX2` |
| `B-RX2` | RF B, RX2 | Channel 1, `RX2` |
| `B-TXRX` | RF B, TX/RX | Channel 1, `TX/RX` |

- **`--antenna`** says which one it is at the start. `RX2`, which it is if nobody says anything, and `TX/RX` are those of RF A.
- **`set connector=B-RX2`** over the [socket](#other-settings-while-samples-come) changes it, alone or together with other keys. That always begins new rings, also from one
  connector of a side to the other. So a ring has samples of one connector only, and its header says of which one. `record_samples` writes that down.
- **`--connected`** is the name of an antenna, once for each, and if wanted the gain in dB that it needs. A name has up to 20 letters, digits, `.`, `-` and `_`, which is
  for a space. This program does nothing with either, and begins with the gain of `--gain`: other programs get both in the answer to `state`, and
  `record_samples --control` writes the name down.
- **The gain stays as it is** if only the connector changes, also if the next antenna needs another one. [The page](../../docs/radio_view.md#the-connector) sends both
  together if `--connected` has a gain for each antenna. The [correction of the clock](#as-if-the-oscillator-had-been-right) goes on with its value, because both sides
  have the same oscillator. Power saving and the file of `--gps` go on too.
- **The bands from RF B need an image that can make them.** It has the name `CHAB` in register 105. Older ones make them only from RF A, and RF B only has the wide
  stream there. If somebody wants its bands all the same, `--channelizer` ends the program at the start, and `set` answers `error` before the samples stop.
- **With `TX/RX` the first 15360 samples of the radio are left out,** 0.25 ms at 61.44 MSPS, after each start and after each overflow. While no stream runs, the switch
  of a side is at RX2, so the first samples can come from there. In a simulation of the FPGA those were up to 0.13 ms. After a start the rings begin behind them, and after
  an overflow they count as missing. If only packets have got lost at USB, the radio has not stopped, and nothing more is left out. With `RX2` this is not needed.
- **An antenna with an amplifier** is better at RX2. This program never transmits, but another one that does would send into it at TX/RX.
- **A radio with one side,** such as a B200, has only the first two. `connectors` in the answer to `state` says it.

| In the answer to `state` | |
| --- | --- |
| `connector` | The one that is chosen. As long as `busy` is 1, that is the one before the change |
| `connectors` | Those that this radio has |
| `bands_on_b_there` | 1 if the image of the FPGA makes the bands from RF B too, and 0 if not. Missing if nobody knows, as with `correct_there` |
| `connected` | The antennas, each as CONNECTOR:NAME or CONNECTOR:NAME:GAIN. Missing if there is no `--connected` |
| `antenna` | `RX2` or `TX/RX`: what UHD calls this connector at its side. Not the name of an antenna |

**On a real radio** this program has only been tried with `A-RX2` yet. A small test program that makes the same calls of UHD has changed 100 times between RF A and RF B,
with a B210 clone with a Kintex-7 on a Raspberry Pi 4: 0.11 s each, the time never went back, and the level of each side stayed within 0.6 dB. RF B alone gave 61.44 MSPS
without a gap. Not measured yet: if each connector of this board is what its name says, how strong its signals are at the others, and the bands from RF B.

## How warm the radio is, and which image it has

The program looks every 5 seconds, in a thread of its own without real-time priority. The samples go on meanwhile, also if the radio takes long for an answer, and so
does the control socket: it says what was found last. Three things can be there, each one without the others:

| | From | Needs |
| --- | --- | --- |
| How warm the radio chip is | The sensor `temp` of UHD | A radio that has it, as the B210 |
| How warm its FPGA is, and three voltages in it | [fpga_sensors](../../ip/fpga_sensors/docs/fpga_sensors_1_0.md) | An image with this block |
| Which version of its image the FPGA has | [fpga_version_registers](../../ip/fpga_version_registers/docs/fpga_version_registers_1_0.md), once each time the radio is opened | An image with this block |

What is not there is no problem, and nothing is said about it. The image of Ettus has neither block. **Both blocks are only looked for with `--control`,
`--channelizer` or `--gps`.** Without them, the program does not ask UHD for the registers.

On the screen there is one line about the image, and the line every 10 seconds ends with the temperatures:

```
image of the FPGA: v1.2.3-4-g89abcdef-dirty, made 2026-12-28 12:34 UTC
10.0 s: 0 gaps with 0 samples, 0 of all; 0 overflows, 0 bad packets; levels -24.1 dB -23.8 dB -24.0 dB; radio chip 38.5 C, FPGA 47.2 C
```

On the socket, an answer has these words after `ok`. Each one can be missing, and then it is not known. A program that is older than this answers with `error`.

| `sensors` | |
| --- | --- |
| `opened` | How often the radio was opened. With another number there can be another image in it, so ask for `version` again |
| `radio_there`, `fpga_there` | 1 if there is such a sensor, and 0 if this radio or this image has none. Missing if nobody knows yet |
| `radio`, `fpga` | Degrees Celsius of the radio chip and of the FPGA |
| `fpga_lowest`, `fpga_highest` | Since the image was loaded into the FPGA, also over a new start of this program. For that the image has to reset its [XADC](../../ip/fpga_sensors/docs/fpga_sensors_1_0.md#what-the-xadc-needs) once |
| `vccint`, `vccaux`, `vccbram`, and each with `_lowest` and `_highest` | Volts |
| `radio_age`, `fpga_age` | Seconds since they were read. After 30 seconds without new ones they are missing |

| `version` | |
| --- | --- |
| `there` | 1 if the image has a version block, 0 if not. Missing if nobody knows yet |
| `date`, `time`, `release`, `options`, `commit` | The registers of [axil_fpga_version](../../ip/axil_fpga_version/docs/axil_fpga_version_1_0.md), with 8 hexadecimal digits each |
| `text` | The text in it, up to 1024 characters. Spaces, ends of lines, `%` and all that is no printable ASCII are written as `%20`, so it is up to 3 times as long here |

[fpga_version_1_0.py](../../dsp_coproc_python/fpga_version_1_0.py) reads the second answer: `FpgaVersion.from_answer(line)`.

- **If something cannot be read,** or says what cannot be (values with only zeros or ones, 400 degrees, a sensor that measures nothing new), it is missing until it
  works again. There is one line about it on the screen, and the samples go on.
- **While the settings change,** the thread waits. The clock of the radio can change then, and a block RAM in the FPGA, as the one with the text, must not be read
  at that time.
- **If the FPGA does not have the name of a block at the first look,** the program does not look again before the radio is opened again.
- **It works with a real radio,** a B210 clone with a Kintex-7 on a Raspberry Pi 4, for two hours without a lost sample. The FPGA had 41 to 49 °C, and its `VCCINT`
  1.007 V with the three bands and 1.028 V with the full radio. Right after the image was loaded, before anything ran, it was 1.048 V for a moment. That is more than the
  1.03 V that DS182 recommends.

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

## As if the oscillator had been right

The oscillator of a radio is a bit off, this one by about -0.73 ppm. So the bands are 1155 Hz beside their place at 1582.5 MHz, and there are 45 samples too few in
each second. The FPGA can correct both, if its image has the [clock correction](../../ip/clock_correction/docs/clock_correction_1_0.md):

```
build/software/usrp_source --channelizer --correct gps --correction-log clock.log --memory /dev/dsp-coproc-bands --device type=b200,fpga=b210_k7.bin
```

**It works with a real radio,** a B210 clone with a Kintex-7 on a Raspberry Pi 4. The radio makes a line at 880 MHz from its own oscillator, and `--correct` moved it as calculated: `-0.71` by
-624.75 Hz instead of -624.80 Hz, with steps of 0.125 Hz in the measurement. In 4 minutes with `gps` there were 61,440,000.15 corrected
samples in a second of GPS, which is 0.002 ppm off. The start was tried in four ways, once each, with an oscillator that was 0.66 ppm too slow:

| | The right value |
| --- | --- |
| `gps` | After 45 s |
| `gps`, with the `--correction-memory` of the start before | At once, 0.004 ppm off |
| `gps:-0.58`, wrong by 0.08 ppm | After 14 s |
| `gps:0.68`, with the wrong sign | After 81 s |

| `--correct` | |
| --- | --- |
| not given | Everything as without this. If a program that was killed has left the correction switched on, it is switched off. With `--control` it can be [switched on later](#switched-on-and-off-over-the-socket) |
| `-0.73` | The oscillator is 0.73 ppm too slow. A positive number is for one that is too fast, as in `$PDSPC` above. Up to 50 ppm |
| `gps` | The FPGA measures it with the pulses of the GPS receiver on the board. No `--gps` is necessary for that, but both together work |
| `gps:-0.73` | The same, but it begins with this value and not with 0. So the samples are right from the first one on |

**With `gps` there are two gears.** The line every 10 seconds says which one it is, and how many seconds of GPS it has:

| | `fast` | `slow` |
| --- | --- | --- |
| When | Nobody knows the value yet, or it was wrong: both halves of the last 10 s, or 30 s if GPS has measured it, are more than 0.05 ppm away from it, on the same side | It begins with a value, or it is there and has 30 s of GPS |
| Mean of | 10 s and more, a new one each second | 30 to 120 s, a new one each 10 s. Less than 0.0005 ppm is no reason to change something |
| Steps, ten in a second | Up to 0.002 ppm. At L1 that is as when a car speeds up with 6 m/s² | Up to 0.001 ppm, as with 3 m/s² |

When there are no pulses any more, the last value stays. If they are wrong by 80 ns more in each of 12 seconds, a value that GPS has measured moves by about
0.01 ppm. After about 30 such seconds it follows them. What the receiver here does in a tunnel is not known. If the oscillator drifts by more than 0.05 ppm in a
minute, the gear changes about 30 times an hour. The one here had at most 0.004 ppm. How long it takes, calculated for an oscillator that is wrong by 0.7 ppm:

| | Within 0.05 ppm | Within 0.01 ppm | Within 0.005 ppm |
| --- | --- | --- | --- |
| `gps` | 45 s | 47 s | 47 s |
| `gps:PPM` that is right | At once | At once | At once |
| `gps:PPM` that is wrong by 0.02 ppm | At once | 32 s | 32 s |
| `gps:PPM` that is wrong by 0.1 ppm | 13 s | 15 s | 16 s |
| `gps:PPM` that is wrong by 1 ppm | 60 s | 62 s | 63 s |
| `gps:PPM` with the wrong sign | 81 s | 83 s | 84 s |

This is the median of 1000 simulations with 30 ns of noise on each pulse, as the data sheet of the receiver says. After a cold start of the GPS receiver, its
first pulse comes about 30 s later. If GPS finds out that a given value was wrong, a line on the screen says so.

**A receiver of satellites has to follow while the correction moves.** In a simulation the loops of ours do that in both gears, for signals of 33 dB-Hz or more.
In the fast gear it lost 8 of 96 satellites with 32 dB-Hz, and BeiDou B1C if the car also brakes. But its position gets wrong by up to 140 m, and in the slow
gear by 120 m, because its filter expects a clock that is steadier than that. If the correction begins with the right value, nothing moves.

How accurate the slow gear is, with the same noise. The real receiver had only 5 ns of it in 4 minutes:

| | Error (one sigma) | At L1 | Corrected samples in a second |
| --- | --- | --- | --- |
| After 30 s | 0.0014 ppm | 2.2 Hz | 0.09 too many or too few |
| Mean of 120 s | 0.0004 ppm | 0.6 Hz | 0.02 |
| The oscillator drifts by 0.01 ppm in a minute, and the mean is always a minute old | 0.01 ppm | 16 Hz | 0.6 |

The noise of a pulse makes one second longer and the next one shorter. So only the first and the last one of the mean count, and the error is 30 ns * √2 / time. A second that
is far away from the others does not count: more than 0.2 ppm from the median, and 9 times as far as half of them are. One that is wrong by more than 50 ppm never does.
The 0.0005 ppm that are too little for a change can come on top. What the correction really was can be compared with the pulses afterwards, see below.

**Only the rate gets right, and not the time.** Errors that are left add up, so the number of a corrected sample is not the time of GPS. For that there is the log.
The AD9361 makes 61,440,000.048 Hz in place of 61.44 MHz, also with a right oscillator. The program takes that from UHD, and the step has it too.

- **It changes nothing about the samples in the rings:** no gap and no jump of the phase. Lost samples are counted as always, because the packets have the number of the
  corrected sample in place of the time.
- **If the FPGA refuses a value, or the radio does not answer,** the samples go on with the correction that it has, and the program tries it again. The line every 10
  seconds says so when that takes long.
- **The program ends** if somebody else has switched the correction or has changed it, or if a FIFO in the FPGA was full. Nobody knows then which time the samples have.
- **[Other settings while samples come](#other-settings-while-samples-come)** begin the correction anew, because the new rings begin with sample 0 again. In the log that is
  the `end` of one start and the `run` of the next one. The value stays, and with `gps` so do the gear and the seconds that were measured: it goes on from
  the last value to the right one, however often somebody tunes. `set ppm=` is such a change too.
  - **In the mode `wide` there is no correction.** The samples are as the radio takes them, and the log has nothing about them. The correction is not forgotten: back
    in the mode `bands` it is on again, with the value from before, or that of `set ppm=`. With `--gps` the oscillator is measured in this mode too, and then the
    correction begins with the newest value. Without it, the next measurement needs 30 good seconds again after more than a minute in this mode.
  - **If the radio refuses the new settings,** the correction begins anew with the old ones, also with the value from before. If the new ones had already begun, the log
    has a `run` for them too, without a line `first` if no samples came.
  - **The gain** changes nothing about it.
- **It is off again when the program ends.** If the radio does not answer then, or the program was killed, it stays on until the next program opens the radio, whichever
  that is: UHD resets the FPGA then, and the channelizer and the correction are off after a reset.
- **Leave `--clock` out** in the [program for a drive](../../docs/live_samples.md#the-program-for-a-drive): the file of `--gps` still says how wrong the oscillator
  itself is, but the samples do not have this error any more.

### Switched on and off over the socket

With `--control` this is possible at any time, also if the program was started without `--correct`:

| Line to the [socket](#other-settings-while-samples-come) | |
| --- | --- |
| `set correct=off` | The samples are as the radio takes them |
| `set correct=gps` | GPS measures the oscillator all the time. It begins with what it has said before, see below. With `ppm=-0.73` in the same line it begins with that |
| `set correct=fixed ppm=-0.73` | This value stays |
| `set correct=fixed` | The value that is in use stays, or it is the one that GPS has said. `error` if there is none |
| `set ppm=-0.72` | For a program that knows how wrong the oscillator is, such as a receiver with a position. With `gps`, GPS goes on from there. With `fixed` it is the new value. `error` if the correction is off |

Each of them begins new rings, also if the value is only a little different. In the mode `wide` the samples go on, and it is for the bands when they come back.

| In the answer to `state` | |
| --- | --- |
| `correct` | `off`, `gps` or `fixed`: what is chosen, also in the mode `wide` |
| `correct_there` | 1 if this radio can do it. 0 if `rate` is not 61440000, or if the image of its FPGA has no [clock correction](../../ip/clock_correction/docs/clock_correction_1_0.md). Missing if the radio did not answer when the program began. Then the program looks again at the next change |
| `ppm` | The correction now. Not there with `off`, as the next two |
| `gear` | `fixed`, `fast` or `slow` |
| `gps_seconds` | How many seconds of GPS the value comes from. 0 if somebody has only said it, and in the first seconds of `gps` |
| `known_ppm`, `known_seconds` | What GPS has said about the oscillator the last time, and from how many seconds. Also there with `off`. Missing if it has not said anything yet |

**What GPS has said before:**

- **With [`--gps`](#the-gps-receiver-on-the-board-of-the-radio)** the program measures the oscillator all the time, also while nothing is corrected. After 30 seconds with
  pulses, `set correct=gps` begins in the slow gear with the right value, and nothing has to move.
- **Without `--gps`** nobody looks at the pulses while the correction is off. Then it is what an earlier `gps` has measured, or the file of `--correction-memory`.
  Nothing says how old that is.
- **If there is nothing,** it begins with the value that was `fixed` until then, or with 0 in the fast gear.

If the FPGA has no correction or no registers for the GPS receiver, the answer is `error`, and the samples have not stopped for that. If the radio refuses the change
later, it gets the old settings again [as always](#other-settings-while-samples-come), also with the correction off or on as it was.

**It works with a real radio,** a B210 clone with a Kintex-7 on a Raspberry Pi 4. In 88 s it went from off to `gps`, off, `fixed`, the full radio, back to the bands
and to `gps` again. Each change took 0.11 to 0.12 s, and no sample was lost. A start with a wrong value, `ppm=-0.4`, was at -0.629 after 15 s and in the slow gear
again after 33 s. A refusal by the radio was only tried with the stand-in.

### The value for the next start

`--correction-memory FILE` keeps what GPS has measured, and the next start begins with it, as with `gps:PPM`:

```
build/software/usrp_source --channelizer --correct gps --correction-memory radio.ppm --memory /dev/dsp-coproc-bands --device type=b200,fpga=b210_k7.bin
```

The file has one line, `$ppm,-0.729963,120,2026-12-29T10:03:11.250Z*5A`: the ppm, the seconds of the mean, and when that was by the clock of this computer.

- **Only what was measured** gets into it, in the slow gear and with 30 good seconds. So a short run changes nothing, and neither does what somebody has said
  with `gps:PPM` or `set ppm=`.
- **It is written** as soon as there is a value, then once a minute, and at the end. A new file takes the place of the old one, so it is whole also if the power
  goes off. The samples do not wait for the disk. If it does not take the file, a line on the screen says so, and the program tries it again. If the folder is
  not there, that line comes at the start.
- **If the file is missing or damaged,** or says more than 49 ppm, the program begins without it, and says so. A value in `gps:PPM` counts more than the file.
- **With `--control`** the file is also possible without `--correct gps`, or with a value for it. It is for a later
  [`set correct=gps`](#switched-on-and-off-over-the-socket) then. With `--gps`, what is measured while the correction is off gets into it too.
- **Nothing else can be in it.** The program ends at once if the file has more than 200 bytes, such as a log, or is also that of `--gps` or `--correction-log`.
- **Each radio needs its own file.** With that of another one it begins with a wrong value, until GPS says so. An oscillator that is cold can be a bit off too.

### The log of the correction

`--correction-log` writes a line for each change and for each pulse of the GPS receiver behind the end of a file. S counts the corrected samples, N those of the radio, and T
the 40 MHz of its oscillator:

```
$run,7,61440000,1582500000,1575420000,1561098000,1601718750,2026-12-28T12:35:18.904Z*68
$change,7,0,17,0,72057541435884288,-0.73*33
$first,7,122880*4C
$pps,311,12287991,3385424,2,2026-12-28T12:35:19.123Z*7C
$end,7,stopped*31
```

| Line | What is in it |
| --- | --- |
| `run` | From here on it is another start, of the program or after other settings. Number of the start, rate and center of the radio, centers of the bands, and the time of this computer |
| `change` | Start, S0, P0 as whole samples and in steps of 2^-56, step in 2^-56, and the ppm |
| `first` | Start, and S of the first samples in the rings |
| `pps` | Number of the pulse, N, T, fifths of a period of T, and the time of this computer. If the program was too slow for a pulse, its number is missing |
| `end` | Start, and why there is nothing more |

Neither the samples nor other settings wait for the disk. If it does not take any more, the log ends, the samples go on, and the line every 10 seconds says so. The next
start after other settings tries it again.

Corrected sample S is where sample P0 + (S - S0) * step of the radio would be. These are whole numbers, so everything can be calculated to the last bit:

```
from dsp_coproc_python.clock_log_1_0 import read_logs
log = read_logs("clock.log")[-1]               # for the rings of the bands that are there now
sample = log.sample_of_ring(15.36e6, 1000)     # number 1000 of the ring with 15.36 MSPS, as a corrected sample
log.raw_position(sample), log.utc(sample)      # as a sample of the radio, and its time by GPS
```

**After other settings the last start is not the one of older samples,** and nothing would say that their time is wrong. Theirs is the last one that had `begun` before them.
Files of `record_samples` and rings of `receive_samples` also begin later than the rings here. How much later is their `begin`:

```
import json
from datetime import datetime
from pathlib import Path
recording = json.loads(Path("window/recording.json").read_text())
log = [log for log in read_logs("clock.log") if log.begun <= datetime.fromisoformat(recording["utc"])][-1]
sample = log.sample_of_ring(15.36e6, 1000, recording["files"][0]["begin"])     # number 1000 of the first file
```

The wide stream has no start in the log, and neither have bands while the correction is off. So nothing there is for these samples, and the last start in it has an `end`.
With `--control` the log is also possible without `--correct`. It is empty until somebody switches the correction on.

The clock of the computer only says which second a pulse was. It must not be wrong by more than 0.4 s, or `utc()` needs the second from somewhere else.

`python -m dsp_coproc_python.clock_log_1_0 clock.log` says for each start when it was and with which frequencies, and how many corrected samples there were from pulse to
pulse. It should be 61,440,000.

## Power saving

```
build/software/usrp_source --channelizer --power-saving on --memory /dev/dsp-coproc-bands --device type=b200,fpga=b210_k7.bin
```

**It is off if nobody asks for it, and off is safer for the board.** `on` is for when the FPGA [gets too warm](#how-warm-the-radio-is-and-which-image-it-has).

With `--power-saving on`, parts of the FPGA stand still while they have nothing to do: the channelizer and the [correction before
it](../../ip/clock_correction/docs/clock_correction_1_0.md) between two samples, or all the time without the bands, and the filters of UHD while nobody uses them.
The samples are the same.

| By the estimate of Vivado for the image with this switch, without what the FPGA always needs | Off | On |
| --- | --- | --- |
| The bands | 1.35 W | 0.88 W |
| The bands with the correction | 1.47 W | 1.01 W |
| The wide stream | 0.77 W | 0.40 W |
| No samples | 0.62 W | 0.19 W |

Nobody has measured the power on a board.

- **With less load the core voltage of the FPGA goes up,** at least on the B210 with a Kintex-7 that was tried. Its data sheet recommends at most 1.03 V (DS182, table 2),
  and the absolute maximum is 1.1 V. See the [measurement](#power-saving-on-a-real-radio) below.
- **It changes the weak lines in the spectrum** that the radio makes itself. Some are only there with it, and others only without it: see below, too.
- **With `--control`** it can be changed at any time: `set power_saving=on` and `set power_saving=off`. Each change begins [new rings](#other-settings-while-samples-come),
  also in the mode `wide`. If the mode or the correction of the clock changes, it stays as it is.
- **At the end** the program switches it off, together with the correction, so that the next program finds the FPGA as after a reset. If the radio does not answer then, or
  the program was killed, it stays on until the next program opens the radio, whichever that is: UHD resets the FPGA then. Until then the core voltage can be the one
  without samples, the highest of all.

| In the answer to `state` | |
| --- | --- |
| `power_saving` | `on` or `off` |
| `power_saving_there` | 1 if this radio can do it, and 0 if the image of its FPGA cannot. That is one from before there was power saving, or one that was made without it. Missing if nobody knows, as with `correct_there` |

If the FPGA cannot do it, `--power-saving on` ends the program, and `set power_saving=on` answers `error` before the samples stop. `off` is always possible.

### Power saving on a real radio

A B210 clone with a Kintex-7 on a Raspberry Pi 4, two runs with the same steps: one with power saving always off, and one that switched it on five times. `VCCINT` was
read about 40 times a second.

| Mean of `VCCINT` | Off | On |
| --- | --- | --- |
| The bands | 1.008 V | 1.024 V |
| The bands with the correction | 1.008 V | 1.021 V |
| The wide stream | 1.026 V | 1.042 V |
| No samples | 1.028 V | 1.043 V |

![The core voltage over the time, with power saving always off and switched on five times](../../docs/power_saving_voltage.png)

- **The highest single value** with power saving was 1.048 V. Without it there had been 1.059 V for a moment, at some start of the radio.
- **The FPGA** was 1 to 2 °C cooler, but only 12 to 20 s after each change. Nobody has waited for the end of that.
- **No sample of the bands was lost,** and a change took 0.11 s. The wide stream had two gaps of about 35 ms in each of the two runs, so they do not come from power
  saving. The sensors were read much more often than usual.

These lines changed. The numbers are dB-Hz over the noise beside the line, within 3 kHz, at a gain of 70 dB with an antenna. They come from 16 recordings of 6 s: 4 with
power saving, 4 without it in between, and 8 of the other run. A line is only here if it was stronger in all recordings of one kind than in all of the other kind, if it
changed by 4 dB or more, and if it had at least 25 dB-Hz in one of them. "–" is 20 or less.

| MHz | Off | On | |
| --- | --- | --- | --- |
| 1600.000 | 63 | 54 | 8 times the 200 MHz of the FPGA |
| 1599.480 and 1600.520 | 47 | 26 and – | 0.520 MHz beside 1600 |
| 1599.669 and 1600.331 | 22 and 27 | 39 and 37 | 0.331 MHz beside 1600, with weaker ones up to 20 kHz around them |
| 1598.959 and 1601.041 | 32 and 31 | 27 | 1.041 MHz beside 1600, twice the 0.520 |
| 1598.586, 1598.595 | 31, 27 | 25, 23 | |
| 1602.880, 1597.440 | 30, 28 | 26, 23 | |
| 1599.496, 1601.146 | 26, 25 | 22, 21 | |
| 1603.108 | 22 | 28 | |
| 1601.062 | 21 | 26 | |
| 1561.439 | – | 30 | |
| 1561.133 | 22 | 26 | |
| 1561.150 | 26 | 22 | |
| 1562.020, 1563.022, 1563.219 | 25 to 26 | – | Not steady without power saving either: 21 to 32 |
| 1573.942 | 25 | 29 | |
| 1580.229 | – | 26 | |
| 1581.368 | 22 | 27 | |

![The change of the spectrum near 1600 MHz with power saving, and the same without it as a check](../../docs/power_saving_lines.png)

- **Near 1600 MHz the strongest lines get weaker with power saving,** and two others come up that are weaker than those were. In the other two bands all changes are small.
- **Why 0.520 and 0.331 MHz** is not known. It could be the switching frequency of a supply on the board, if that one goes down with less load. That is a guess.
- **No new line is at a multiple of 0.32 MHz,** where the pattern of the clocks would have it by calculation. 1597.440, 1600.000 and 1602.880 MHz are such multiples, but
  they get weaker.
- **The same with it and without it:** 1560.000 MHz with 65 dB-Hz (39 times 40 MHz), and a line about every 7.59 kHz in all three bands. Each 16th of them is the
  strongest, with 36 to 42 dB-Hz. Nobody knows where those come from, and it can be something outside of the radio.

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

It ends with the state "failed" if the radio sends nothing for a second, if UHD reports an error, or if the time goes back. And with `TX/RX`, if the next overflow
always comes while [samples are left out](#the-four-connectors), so that none has counted for a second.

Before each start it waits for 1 ms, because the radio chip comes back with some samples of full scale when a side is switched on. Then it throws away what is
there already. That can be packets for the program that had the radio before: the time of a radio went back once at its first packets, and this is the likely reason,
but nobody has seen these packets. Some of them could also come only when the stream runs. UHD then says that the numbers of the packets do not go on, and the first
15360 samples of the radio are left out, with each connector. That is room for 2 packets of the bands, or 4 of the wide stream.

## Test

`python -m unittest software/usrp_source/test_usrp_source_1_0.py`, and the same with `test_control_1_0.py` for the settings that change,
`test_connector_1_0.py` for the connectors, `test_switched_correction_1_0.py` for the correction that is switched on and off,
`test_power_saving_1_0.py` for power saving, `test_satellites_1_0.py` for the satellites, and `test_sensors_1_0.py` for the temperatures and the version of the image.
`test_view_1_0.py` runs the program together with the [view in a web browser](../../docs/radio_view.md). They use the stand-in for UHD in
[stand_in](stand_in/uhd_1_0.cpp). It is a radio with two sides, and can also be one with a single side, one with a GPS receiver, one that receives a carrier, one with
[sensors and a version](stand_in/fpga_blocks_1_0.hpp), or one with a [clock that is wrong](stand_in/clock_correction_1_0.hpp). To compile it for that:
`make -C software/usrp_source UHD=stand_in`.
