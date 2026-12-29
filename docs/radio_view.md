<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# The radio in a web browser

`radio_view_1_0` shows what a radio receives while [usrp_source](../software/usrp_source/README.md) takes its samples: spectrum and waterfall, the level of each
channel, lost samples, and what the GPS receiver on its board says. It can also tune the radio. A browser on any computer or phone in the same network is
enough.

```mermaid
flowchart LR
  radio["usrp_source"] -- "samples" --> rings[("Rings in<br/>shared memory")] --> view["radio_view"]
  radio -- "--gps" --> file["radio.nmea"] --> view
  radio <-- "--control" --> view
  view -- "HTTP" --> page["Web browsers"]
```

It is a program of its own, and only reads the samples. So it can begin and end while the radio runs, and nothing depends on it. It needs Python with numpy, a C
compiler for the [ring](live_samples.md#the-ring), and nothing from UHD or the internet.

**It has run on a Raspberry Pi 4 with a real radio,** a B210 with a Kintex-7, but not on the KR260 yet. [Below](#what-has-been-tried) is what has been tried.

## How to start it

All of it runs on the computer with the radio, here 192.0.2.1, in the folder of this repository. Once:

```
sudo apt install g++ make pkg-config libuhd-dev libboost-dev uhd-host python3-numpy
sudo uhd_images_downloader -t b2xx
make -C software/usrp_source
```

Then the program with the radio, and the view beside it:

```
build/software/usrp_source --channelizer --memory /dev/shm/bands --bytes 536870912 --gps radio.nmea --control /dev/shm/radio-control --device type=b200,fpga=b210_k7.bin &
python3 -m dsp_coproc_python.radio_view_1_0 --listen 192.0.2.1:8080 --memory /dev/shm/bands --gps radio.nmea --control /dev/shm/radio-control
```

**Then http://192.0.2.1:8080/ is the page,** for every computer and phone in the same network.

- **Against lost samples:** give UHD more memory for USB, after each start of the computer: `echo 1000 | sudo tee /sys/module/usbcore/parameters/usbfs_memory_mb`. And let
  it have [real-time priority](../software/usrp_source/README.md#on-the-kr260).
- **It does not matter which of the two begins.** If `usrp_source` ends, the page waits for the next one, and if the view ends, the page connects again by itself.
- **A radio with the FPGA of Ettus** has no channelizer and no registers for a GPS receiver. There, `--channelizer`, `--gps` and `fpga=` are left out. The page then
  shows the full radio.
- **In a container,** as the one [for a PC with a radio](../software/usrp_source/README.md#without-a-kr260-on-a-pc), both have to be in the same one, because they
  share `/dev/shm`: `docker exec -it radio bash`, and there the same commands, without the installation.
- **To another computer** the samples can go at the same time, with [send_samples](live_samples.md#over-the-network). It disturbs neither of them. After each change of a
  setting but the gain, the other side begins again by itself, if it was started with the loop that is described there.
- **512 MB for the samples** are more than the view needs. They are for `send_samples`. For the view alone 64 MB are enough: `--bytes 67108864`.

| Option of the view | |
| --- | --- |
| `--listen ADDRESS:PORT` | An address of this computer, as a number. `0.0.0.0` is all of them |
| `--memory PATH` | With the samples, the same as for `usrp_source` |
| `--rings FILE`, `--wide FILE` | The files of the rings, if `usrp_source` has a `--ring`. Then both are what is given there |
| `--gps FILE` | What `usrp_source --gps` writes. Without it the page has no position and no satellites |
| `--control PATH` | The socket of `usrp_source --control`. Without it nobody can change the settings, and the page does not know the gain |
| `--view-only` | Nobody can change the settings, but the page shows them |
| `--name NAME` | [Another name](#who-can-use-it) of this computer. More than once if needed |
| `--share X` | How much of [one core](#how-much-it-costs) it may take: 0.12 if not given |

**Without a radio** there is a demonstration, with samples, a control socket and satellites that are all made up:

```
python3 -m dsp_coproc_python.radio_view_demo_1_0 --listen 127.0.0.1:8080
```

`--lose 20` loses some samples every 20 s, `--fail 30` lets the radio fail after 30 s and come again after 5, and options of the view such as `--view-only` go
there.

## The page

- **What is shown:** one spectrum with its waterfall below, on the same axis. With `3 subchannels` a tap on one of the three chooses it. These are the bands of
  `usrp_source --channelizer`. `Full radio` is the wide stream, with all that the radio receives.
- **Reading a value:** a mouse, a finger or the arrow keys set a marker. It jumps to the strongest frequency close by, and in the waterfall it also says when that
  was. Without a marker the strongest frequency of all is shown.
- **Tuning:** the center of the radio, that of each subchannel, the mode and the gain are typed in, and `Apply` sends them together. If only the center is typed, the
  subchannels move along with it. `GNSS L1` fills in the four frequencies for navigation satellites, also for `Apply`.
- **When something is not possible,** the page says which values are, and all stays as it was. If the radio refuses a setting, it gets the old ones again, which
  takes some seconds.
- **The level** should be between -60 and -12 dB. Otherwise there is a hint at the subchannel and at the gain. The page does not see if a signal beside it is too strong
  for the filter of a subchannel. Then the lines of `usrp_source` say `(too large!)`.
- **GPS:** position, height, speed and time, and all satellites by system with their strength, and if they are used, only tracked, or only in view.
- **`Oscillator`** is how wrong that of the radio itself is. With `usrp_source --correct` the subchannels do not have this error any more, and the page does not say so. `Full radio`
  always has it, for all programs that use the samples.
- **More than one page** can be open. Each has its own subchannel, bins and updates, but there is only one radio: if somebody tunes it, all see that.
- **At most 5 in one browser** can be seen at the same time, side by side. It makes only 6 connections to one computer, and `Apply` needs one too. A page that nobody
  sees, in another tab or on a phone that is locked, gives its own back after 5 s. So its waterfall has a gap then.

## Who can use it

**There is no password, and nothing is encrypted.** Everybody in the same network who opens the page

| | |
| --- | --- |
| sees | the spectrum and the settings, and with `--gps` where the antenna is, to some metres, and the satellites |
| can change, but not with `--view-only` | the frequencies, the mode and the gain. That interrupts the samples for all programs that use them |
| cannot | get the samples themselves, or see who else looks |

So this is for a network at home where you trust everybody, and never for a port that can be reached from the internet. From elsewhere, use a tunnel such as
WireGuard. If others should not see the place, leave `--gps` out, here and not at `usrp_source`.

Web sites that somebody in this network looks at cannot use it:

- **They cannot change the settings.** A change has to come as `application/json`, and a browser says from which site it is. If that is another one, it is
  refused.
- **They cannot read along.** A name of their own that leads to the address of the radio would make a browser believe that this is their site. So the view only
  answers to an address, `localhost`, the name of the computer with or without `.local`, and the names of `--name`.
- The page itself asks no other computer for anything. A link to a map only does something when somebody clicks on it. Then the web site with the map gets the
  place.

## What the numbers mean

**The spectrum** has `bins` values over the whole rate of the channel. Their middle is the center, and the first one is half of the rate below it.

- **0 dB is a carrier of full scale,** if it is in the middle of a bin. The window is that of Blackman and Harris with four terms: between two bins a carrier is
  0.8 dB weaker, and what it leaves elsewhere is 92 dB below it, from the 4th bin beside it on.
- **Noise has another scale.** In a bin there is what comes in over 2.0 times the distance of two bins. So noise is 3 dB lower with twice as many bins, and a
  carrier is not.
- **`mean`** is the average power, and **`peak`** the strongest of all single transforms since the last update. A short burst is in the peak, and hardly in the
  mean.
- **It only looks at a part of the samples,** in pieces that are spread over the whole time, not at regular distances. An event says how much it was, in
  `seconds`, and the page does so if the mouse is on the numbers above the spectrum. A single burst between two pieces is not seen. One that comes again and again is.
- **Pieces with lost samples are left out,** because the zeros there would show frequencies that do not exist.
- **The ends of a channel** are what the filters leave there: they keep 90 % of the rate. With 8 bits the noise of rounding is at about -77 dB with 1024 bins.

**The level** of a channel is the one that `usrp_source` says: of I and Q alone, so that a carrier of full scale has -3 dB. [About -30
dB](../software/usrp_source/README.md#on-the-kr260) is right for 8 bits. -120 dB says that all samples are 0.

**Changing a setting** ends the rings and makes new ones, but for the gain. All programs that use the samples have to begin again. If the center moves, the
subchannels that were not given move with it. What is the same as before is not sent, so nobody loses samples for that.

**The names of satellites** are those of RINEX, as in `G05`: G is GPS, R GLONASS, E Galileo, C BeiDou, J QZSS and S SBAS, whose number is 100 less than its PRN.
A position goes away after 10 s without a new one, and satellites and oscillator after 30 s. All of them do when the receiver has said nothing for 10 s.

## How much it costs

It must not cost samples. So its priority is low (`nice` 10), it reads only the pieces that it transforms, and it does nothing while no page is open. It
measures what it takes of the processor, and makes as many transforms as fit into `--share`. A faster computer sees more of the samples, and not less work.

Measured on a PC with a Core i5-1135G7, with samples in real time and other programs that keep the clock of the processor high:

| Pages | Of one core | Of the samples it saw | |
| --- | --- | --- | --- |
| | | Band 0, 15.36 MSPS | Wide stream, 61.44 MSPS |
| None | 0 % | | |
| 1024 bins, 1 update a second | 12.0 % | 27 % | 6.6 % |
| 1024 bins, 10 a second | 12.2 % | 31 % | 6.7 % |
| 4096 bins, 10 a second | 12.1 % | 25 % | 5.2 % |
| 8 pages with the same, 1024 bins, 1 a second | 12.0 % | 26 % | 6.0 % |
| All three bands, 1024 bins, 10 a second each | 12.6 % | 7 %, the others 24 and 12 % | |

- **Without the transforms** it needs 0.9 % with one update a second and 1.1 % with ten, for 1024 bins. One transform of 1024 points takes about 27 µs then, with
  all that belongs to it.
- **On a Raspberry Pi 4** it takes 11 % of one core with one page, and nothing without one. With 1024 bins it sees 3.9 % of the samples of band 0 with one update a
  second, and 3.2 % with ten.
- **Memory:** 22 MB on the PC and 40 MB on the Raspberry Pi, and the rings, which are there anyway.
- **The network:** a page gets 7 kB a second with 1024 bins and one update a second, and 120 kB with 4096 and ten.

## What a browser gets

For other programs that want the same. Errors are JSON with `error`, a text for a human.

`GET /` is the page, with `/radio_view_1_0.css` and `/radio_view_1_0.js`.

`GET /events?channel=0&bins=1024&rate=1` are [server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html): channel 0 to 2 (all the same
for the wide stream), 256, 512, 1024, 2048 or 4096 bins, and 1, 2, 5 or 10 spectra a second. Anything else is a 400. Up to 8 pages at a time, then a 503. One
that reads too slowly misses events, and one that takes nothing for 10 s is thrown out. So is one that needs more than 10 s to send its request.

- **`radio`:** at once, when something changes, and every second.

  | | |
  | --- | --- |
  | `running`, `problem` | Whether samples come, and a text if something is not as it should be. Else `null` |
  | `mode`, `rate`, `bits` | `bands` or `wide`; Hz of the wide stream; bits of the radio for I and for Q each |
  | `center`, `bands`, `gain` | Hz, a list of three Hz, and dB. `null` without `--control`, or if nothing answers there. `bands` is there in both modes |
  | `gain_range`, `center_range` | `[least, most]`, or `null` as above |
  | `control`, `changing` | Whether settings can be changed, and whether a change is on its way |
  | `channels` | For each ring `center`, `rate`, `level` (dB, `null` if it is not known yet), `lost` (seconds) and `gaps`. Empty before the first program |
  | `seconds` | Of samples since the rings were made |

- **`spectrum`:** as often as asked for, if there were samples. `channel`, `center`, `rate`, `bins`, `time` (UTC in seconds, when the last sample was read),
  `seconds` (how much time of samples is in it), and `mean` and `peak` with one byte for each bin, in base64: `low` + `step` x byte is the level in dB.
- **`gps`:** every second with `--gps`. `heard` and `satellites_age` (seconds since the last sentence, and since the last list of satellites), `position`
  (`latitude`, `longitude`, `height` above the sea, `hdop`, `used`, `speed` in m/s, `time`), `satellites` (`system`, `name`, `cn0`, `elevation`, `azimuth`,
  `used`) and `oscillator` in ppm. What is not known is `null`.

`POST /set` changes settings, with `Content-Type: application/json`:

```
curl -H 'Content-Type: application/json' -d '{"center": 1582.5e6, "bands": [null, 1561.098e6, null], "gain": 50}' http://192.0.2.1:8080/set
```

All of `mode`, `center`, `bands` and `gain` can be left out or `null`. It answers `{"ok": true}` when the new samples come. 400 says that a value is not
possible, 403 that nobody may change something, or that another web site asks, and 409 that the radio has refused it, does not answer, or is busy with another
change.

## What has been tried

`python -m unittest dsp_coproc_python.test_radio_view_1_0` takes about a minute. It checks

- the place and the level of carriers, up to both edges and with all numbers of bins, noise with a known level, a burst that only the peak shows, and lost
  samples
- programs with a radio that end, fail, are killed and come again, and that change the mode, or have another memory
- pages that never read, too many of them, wrong requests, other names and other web sites
- settings that are right, wrong, refused, or not answered, with the radio of the demonstration

`python -m unittest software/usrp_source/test_view_1_0.py` runs it with the real `usrp_source`, and a stand-in for UHD that receives a carrier. Whatever is tuned, in
both modes, the carrier has to be at its own frequency in the spectrum. It also takes a frequency that is not possible, a radio that refuses one, another gain, the
satellites, and programs that are killed and started again.

The page has no test of its own here. By hand, it has been through all of that in Chrome, with the real programs, on a large screen and as on a phone, with two pages at
the same time and with seven tabs, and with `send_samples` and `receive_samples` beside it. Not in Firefox or Safari, and not on a real phone.

With a real radio on a Raspberry Pi 4, for a few minutes each:

| | Result |
| --- | --- |
| Another center, band or mode | The new samples are there after 0.12 to 0.21 s, and the page has them at once. Another gain takes 0.02 s |
| A real carrier at 880 MHz, in band 0 at two places, in band 1 and in the wide stream | Always shown at 880 MHz, to half a bin |
| The three bands | No sample lost, with a page open and with other settings all the time |
| The wide stream | 3 gaps of 33 to 89 ms in 3 minutes, with a page open. None in 25 s without one, which is too short to know if that makes a difference |
| The satellites | All that the GPS receiver on the board hears, of GPS, Galileo, BeiDou and GLONASS |

Not tried: the memory of the KR260 (which is a device and not a file), and many days without a break.
