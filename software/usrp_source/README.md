<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# Live samples from a USRP

`usrp_source` takes the samples of a USRP B210, or of a radio like it, into the [ring of samples](../../docs/live_samples.md), from where the FPGA reads them.

| | What comes over USB | Rings |
| --- | --- | --- |
| Without an option | All 61.44 MSPS, as the radio has them | One, for the front end of the coprocessor |
| `--channelizer` | The three bands that a GNSS receiver needs, 30.72 MSPS together | One for each band, for the receiver |

It compiles against UHD 4.6 of Ubuntu 24.04. Its tests use a stand-in for UHD, which shows what the program does with lost samples and errors.

**With a real radio** it has run on a PC, but not on the KR260 yet. The radio is a B210 with a Kintex-7 in place of the FPGA of Ettus, and the signals were Wi-Fi and
Bluetooth at 2.4 GHz, from an antenna that takes in very little:

| | Result |
| --- | --- |
| The wide stream, 61.44 MSPS with 16 bits | No sample lost in 14 s, also with the image that has the channelizer |
| The three bands, 16 bits, and the GPS receiver on the board at the same time | No sample lost in 10 minutes |
| Strength of the bands next to the wide stream | +6.3, +12.1 and +6.0 dB. It should be +6.0, +12.0 and +6.0 |
| Bluetooth LE, packets with the right checksum | 18 in 20 s in band 0, 12 in 25 s in band 1, 16 in 20 s in band 2. About a third of those that it found |
| The GPS receiver on the board | The right time at once, a position after 10 minutes in a bad place, and an oscillator that is 0.72 to 0.75 ppm too slow |

Not tried yet: signals of navigation satellites, a radio that loses samples, and hours without a break.

## The license, and how to remove it

The source in this folder is ours, under the 2-Clause BSD License like the rest. But it links to UHD of Ettus Research, which is under the GPL, version 3
or later. **So the compiled program may only be passed on under the GPL.**

It is a program of its own. The others only share the ring with it, two files in memory, and have nothing from UHD. To remove the GPL from the project:

1. Delete this folder, `software/usrp_source`. The programs that read its files, `nmea_1_0.py` and `clock_log_1_0.py`, have nothing from UHD and can stay.
2. Delete the last paragraph of [README.md](../../README.md), and the lines about it in [live_samples.md](../../docs/live_samples.md).

Nothing else needs it: neither to compile, nor for tests or CI. What writes the ring then is `play_samples`, or a program for another radio.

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
  `--device type=b200,num_recv_frames=1000,recv_frame_size=16360,fpga=b210_k7.bin`.
- **`recv_frame_size`** is the largest that USB takes. A block of the bands with 16 bits, or 4090 samples with 8, does not fit into what UHD takes by itself.

First measure without this program what USB and the processor can do. No overflow and no dropped sample is the aim:

```
/usr/libexec/uhd/examples/benchmark_rate --args type=b200,num_recv_frames=1000,recv_frame_size=16360,master_clock_rate=61.44e6 --rx_rate 61.44e6 --rx_otw sc8 --rx_cpu sc16 --rx_stream_args spp=4090 --duration 60
```

## With the channelizer

```
build/software/usrp_source --channelizer --memory /dev/dsp-coproc-bands --device type=b200,num_recv_frames=1000,recv_frame_size=16360,fpga=b210_k7.bin
```

The image needs the [channelizer](../../ip/channelizer/docs/channelizer_1_0.md) with its registers. The program finds out if it has them, sets the frequencies of the
bands from where the radio really is, and switches it on before the stream begins. The image starts with it switched off, so everything else works as with an ordinary B210.

Every 10 seconds the program says the level of each band, and if samples were too large for its filter.

## The GPS receiver on the board of the radio

Some radios have one, here a u-blox MAX-M10S. It cannot correct the oscillator of the radio, but the FPGA can measure how wrong it is. The program writes
both down while it takes samples, if it is asked to:

```
build/software/usrp_source --channelizer --gps drive.nmea --memory /dev/dsp-coproc-bands --device type=b200,num_recv_frames=1000,recv_frame_size=16360,fpga=b210_k7.bin
```

- **What is in the file:** the NMEA sentences of the receiver as they come, twice a second, and every 10 seconds one about the oscillator:
  `$PDSPC,123519.00,-0.6640,10*6D` says that at 12:35:19 UTC it was 0.664 ppm too slow. The other programs read it with
  [nmea_1_0.py](../../dsp_coproc_python/gnss/nmea_1_0.py), and most programs for maps can too.
- **It has your position in it.** Git ignores `*.nmea` here. What the program says on the screen has no position.
- **What it is for:** a [reference](../../docs/live_samples.md#next-to-another-receiver) for our own positions, and a shorter first search.
- **Nothing depends on it.** Without an antenna, or when the receiver says nothing, the samples come as always. The line every 10 seconds then ends with
  `GPS: no position` or `GPS: silent`. If the disk is full or the FPGA does not answer any more, only this file ends. The samples themselves are never changed.
- **It needs its own antenna and time:** about 5 minutes under the open sky after the radio was switched on, because it has no battery.
- **It needs registers in the FPGA** that the B210 of Ettus does not have, with the bytes from the receiver and the measured clock. The program ends at once if
  they are missing. It reads them itself, because UHD only finds a GPS receiver if that has already been set up when UHD begins.

A thread of its own does this, without real-time priority, so an SD card that takes long to write does not hold the samples up.

## As if the oscillator had been right

The oscillator of a radio is a bit off, this one by about -0.73 ppm. So the bands are 1155 Hz beside their place at 1582.5 MHz, and there are 45 samples too few in
each second. The FPGA can correct both, if its image has the [clock correction](../../ip/clock_correction/docs/clock_correction_1_0.md):

```
build/software/usrp_source --channelizer --correct gps --correction-log clock.log --memory /dev/dsp-coproc-bands --device type=b200,num_recv_frames=1000,recv_frame_size=16360,fpga=b210_k7.bin
```

**It works with a real radio,** a B210 clone with a Kintex-7 on a Raspberry Pi 4. The radio makes a line at 880 MHz from its own oscillator, and `--correct` moved it as calculated: `-0.71` by
-624.75 Hz instead of -624.80 Hz, with steps of 0.125 Hz in the measurement. In 4 minutes with `gps` it had the right value after 120 s. From then on there were 61,440,000.15 corrected
samples in a second of GPS, which is 0.002 ppm off. The accuracy of single times below is calculated.

| `--correct` | |
| --- | --- |
| not given | Everything as without this. If a program that was killed has left the correction switched on, it is switched off |
| `-0.73` | The oscillator is 0.73 ppm too slow. A positive number is for one that is too fast, as in `$PDSPC` above. Up to 50 ppm |
| `gps` | The FPGA measures it with the pulses of the GPS receiver on the board. No `--gps` is necessary for that, but both together work |

**With `gps`** the program begins with 0 ppm and waits for 30 good seconds. From then on it takes the mean of up to 120 s, and looks every 10 s if it has changed by more than
0.0005 ppm. It gets there in steps of up to 0.001 ppm, ten in a second. At L1 such a step is 1.6 Hz, and all together are as when a car speeds up with 3 m/s², so a receiver
that follows satellites should keep them. The first 0.73 ppm take about 75 s. When there are no pulses any more, the last value stays.

How accurate that is, with 30 ns of noise on each pulse. This number is a guess, and has to be measured:

| | Error (one sigma) | At L1 | Corrected samples in a second |
| --- | --- | --- | --- |
| After 30 s | 0.0014 ppm | 2.2 Hz | 0.09 too many or too few |
| Mean of 120 s | 0.0004 ppm | 0.6 Hz | 0.02 |
| The oscillator drifts by 0.01 ppm in a minute, and the mean is always a minute old | 0.01 ppm | 16 Hz | 0.6 |

The noise of a pulse makes one second longer and the next one shorter. So only the first and the last one of the mean count, and the error is 30 ns * √2 / time. A second that
is far away from the others does not count: more than 0.2 ppm from the median, and 9 times as far as half of them are. One that is wrong by more than 50 ppm never does.
A simulation of 15 minutes with this noise gives the same numbers. The 0.0005 ppm that are too little for a change can come on top. What the correction really was can be
compared with the pulses afterwards, see below.

**Only the rate gets right, and not the time.** Errors that are left add up, so the number of a corrected sample is not the time of GPS. For that there is the log.
The AD9361 makes 61,440,000.048 Hz in place of 61.44 MHz, also with a right oscillator. The program takes that from UHD, and the step has it too.

- **It changes nothing about the samples in the rings:** no gap and no jump of the phase. Lost samples are counted as always, because the packets have the number of the
  corrected sample in place of the time.
- **If the FPGA refuses a value, or the radio does not answer,** the samples go on with the correction that it has, and the program tries it again. The line every 10
  seconds says so when that takes long.
- **The program ends** if somebody else has switched the correction or has changed it, or if a FIFO in the FPGA was full. Nobody knows then which time the samples have.
- **It is off again when the program ends.** If the radio does not answer then, or the program was killed, it stays on until the next program opens the radio, whichever
  that is: UHD resets the FPGA then, and the channelizer and the correction are off after a reset.
- **Leave `--clock` out** in the [program for a drive](../../docs/live_samples.md#the-program-for-a-drive): the file of `--gps` still says how wrong the oscillator
  itself is, but the samples do not have this error any more.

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
| `run` | Number of the start, rate and center of the radio, centers of the bands, and the time of this computer |
| `change` | Start, S0, P0 as whole samples and in steps of 2^-56, step in 2^-56, and the ppm |
| `first` | Start, and S of the first samples in the rings |
| `pps` | Number of the pulse, N, T, fifths of a period of T, and the time of this computer. If the program was too slow for a pulse, its number is missing |
| `end` | Start, and why there is nothing more |

Corrected sample S is where sample P0 + (S - S0) * step of the radio would be. These are whole numbers, so everything can be calculated to the last bit:

```
from dsp_coproc_python.clock_log_1_0 import read_logs
log = read_logs("clock.log")[-1]
sample = log.sample_of_ring(15.36e6, 1000)     # number 1000 of the ring with 15.36 MSPS, as a corrected sample
log.raw_position(sample), log.utc(sample)      # as a sample of the radio, and its time by GPS
```

The clock of the computer only says which second a pulse was. It must not be wrong by more than 0.4 s, or `utc()` needs the second from somewhere else.

`python -m dsp_coproc_python.clock_log_1_0 clock.log` says how many corrected samples there were from pulse to pulse. It should be 61,440,000.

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

`python -m unittest software/usrp_source/test_usrp_source_1_0.py`, with the stand-in for UHD in [stand_in](stand_in/uhd_1_0.cpp), which can also be a radio with a GPS receiver and a
[clock that is wrong](stand_in/clock_correction_1_0.hpp). It takes two minutes. To compile it for that:
`make -C software/usrp_source UHD=stand_in`.
