<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# The radio in a web browser

`radio_view_1_0` shows what a radio receives while [usrp_source](../software/usrp_source/README.md) takes its samples: spectrum and waterfall, the level of each
channel, lost samples, and what the GPS receiver on its board says. One can zoom in until two carriers with some Hz between them are two, and tune the radio. A
browser on any computer or phone in the same network is enough.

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
| `--benchmark` | Nothing but a table of what [a zoom costs](#what-a-zoom-costs) on this computer. It takes some seconds, and needs no radio and no other option |

**Without a radio** there is a demonstration, with samples, a control socket and satellites that are all made up:

```
python3 -m dsp_coproc_python.radio_view_demo_1_0 --listen 127.0.0.1:8080
```

In each subchannel, at 31 % of its rate above its center, there are two carriers that are 400 Hz from each other. In the whole spectrum they are one, with any
number of bins. In a zoom to 100 kHz or less there are two.

`--lose 20` loses some samples every 20 s, `--fail 30` lets the radio fail after 30 s and come again after 5, and options of the view such as `--view-only` go
there.

## The page

- **What is shown:** one spectrum with its waterfall below, on the same axis. With `3 subchannels` a tap on one of the three chooses it. These are the bands of
  `usrp_source --channelizer`. `Full radio` is the wide stream, with all that the radio receives.
- **Reading a value:** a mouse, a finger or the arrow keys set a marker. It jumps to the strongest frequency close by, and in the waterfall it also says when that
  was. Without a marker, or after `Escape`, the strongest frequency of all is shown. `P` puts the marker there.
- **Zoom:** a drag sideways over a part of the spectrum or of the waterfall shows only this part, but with [all of the bins](#zoom-and-move).
- **Tuning:** the center of the radio, that of each subchannel, the mode and the gain are typed in, and `Apply` sends them together. If only the center is typed, the
  subchannels move along with it. `GNSS L1` fills in the four frequencies for navigation satellites, also for `Apply`.
- **When something is not possible,** the page says which values are, and all stays as it was. If the radio refuses a setting, it gets the old ones again, which
  takes some seconds.
- **The level** should be between -60 and -12 dB. Otherwise there is a hint at the subchannel and at the gain. The page does not see if a signal beside it is too strong
  for the filter of a subchannel. Then the lines of `usrp_source` say `(too large!)`.
- **GPS:** position, height, speed and time, and all satellites by system with their strength, and if they are used, only tracked, or only in view.
- **More than one page** can be open. Each has its own subchannel, bins and updates, but there is only one radio: if somebody tunes it, all see that.
- **At most 5 in one browser** can be seen at the same time, side by side. It makes only 6 connections to one computer, and `Apply` needs one too. A page that nobody
  sees, in another tab or on a phone that is locked, gives its own back after 5 s. So its waterfall has a gap then.

### Zoom and move

| | On the whole channel | In a zoom |
| --- | --- | --- |
| Drag sideways, with the mouse or a finger | Selects the range to zoom to | Moves what is shown, as if one pulled the paper. The width stays the same |
| Turn the wheel | Zooms in where the mouse is | In and out where the mouse is. A wheel that also turns sideways moves |
| Two fingers | Zoom in between them | In and out, and move |
| `Shift` and drag | Selects a range | Selects a range, to go further in |
| `+` and `-` | Half of the width | Half and twice the width, around the marker if it is in the picture, or else around the middle |
| `,` and `.` | | Move by a tenth of the width, to lower and to higher frequencies |
| `Zoom out` | | One step back. To move is no step, and what is shown stays in the picture |
| `Full`, a double click, a double tap, or `0` | | The whole channel |

The keys need the focus on the plots: a click there, or `Tab`, and then the page also says which keys there are. `Escape` during a drag brings back what was
there before. A finger that moves up or down still moves the page, and so does the wheel where it would zoom out of the whole channel, and as long as a turn
goes on that has moved the page already. With `Ctrl` it is left to the browser.

- **The line above the plots** says what is shown, such as `Subchannel 0, 15.0 kHz a bin` or `Zoom 1575.791 to 1576.409 MHz, 604 Hz a bin`, and `not measured
  yet` if no samples come. The line below it has the buttons and all other notes. On a small phone the end of a long one is cut off, so that the plots stay
  where they are.
- **It is there at once.** What the page knows already is drawn at its new place while the mouse moves, and what it does not know stays empty. When the mouse
  rests for 0.2 s or is let go, the view makes a real spectrum of the new range, which takes [some hundredths of a
  second](#the-first-spectrum-of-a-new-range).
- **At the end of the channel** it stops, with `Edge of the subchannel` or `Edge of the radio's range`. It does not tune the radio by itself, because that would
  interrupt the samples of all other programs. For that there are the settings.
- **The marker** was put on one bin, and a carrier can be anywhere in it. When a zoom shows finer bins, the marker moves to the strongest of those that were in
  the old one. So `P` and then `+` again and again leads to a carrier. A mouse that rests keeps the marker below it instead. `not in view` says that the marker
  is outside of what is shown.
- **When updates come clearly less often than chosen,** the page says `3.7 updates a second to spare the processor`, or `1 update in 2.4 s`.
- **The narrowest range** depends on the number of bins, and with fewer of them it is narrower. `Wider than selected: 1024 bins need 4.10 kHz` says that this
  was reached. [Here is why](#how-the-zoom-works). The page learns the limit with the first zoom, so only that one can jump to a wider range when its spectrum
  comes. What is below the mouse stays there.
- **The waterfall keeps its lines,** each at its frequencies. Those from before a zoom are as coarse as they were. Noise has the same color in all of them, so a
  carrier in an old line can have another color than now. The marker says its real level.
- **Another center** does not end a zoom, as long as the range is still in the channel. Another subchannel or mode does, and so does loading the page again.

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

## How the zoom works

A zoom shows a part of a channel with as many bins as the whole channel had. So the bins are really closer to each other, and it is not only the same picture
enlarged. For that, the wanted part is filtered out of the samples, only every so many of them is kept, and the transform is a short one at this low rate.

```mermaid
flowchart LR
  ring[("Ring<br/>61.44 MSPS")] --> first["Filter<br/>1 of 56"] --> second["Filter<br/>1 of 8"] --> third["Filter<br/>1 of 8"] --> transform["Transform of<br/>1750 points"] --> middle["1024 of them<br/>are shown"]
```

That is a zoom from 61.44 MHz to 10 kHz, with 9.8 Hz a bin. One transform sees 0.1 s of samples: as always, the time is 1 divided by the distance of two bins.

- **The stages** are chosen for each range, so that there is the least to do. The first one has only 2 or 3 coefficients for each sample when the zoom is large,
  because only little of what it lets through will be left at the end. The last one is the good one, and has little to do. A zoom of less than 2.7 has no
  filter: a longer transform, of which the middle is shown, is less work.
- **Nothing is multiplied with an oscillator.** The coefficients are those of a low pass that was moved to the wanted part. What is left of the shift is only
  the choice of the results of the transform. So there are no lines of an oscillator.
- **Few updates or many:** if one transform takes a short time, the transforms are spread over the samples as without a zoom. If it takes long, the filters
  follow the samples as they come, and there is a new transform after each half of the last one, or more often if the page wants that.
- **Lost samples** are never inside of a transform. The filters begin again behind each gap. If gaps are closer to each other than one transform is long, there
  is no picture.
- **The first picture of a new range** is made from samples that are in the ring already, so nobody has to wait for new ones. That is what makes it possible to
  move the range with the mouse.

How good it is, with samples of 16 bits, for zooms from 1.5 to 1000, and tested up to the most that is possible:

| | |
| --- | --- |
| The shown range | It has all of the wanted one, is at most 10 % wider, usually 1 to 2 %, and never goes beyond the channel |
| A carrier | At its frequency to half a bin, and with its level to 0.3 dB, with what a byte rounds. Only between two bins it is 0.8 dB weaker, as without a zoom |
| Flat | To 0.1 dB in the middle of the bins. The filters are not flat, up to 25 dB at the ends, but that is known and taken out |
| What is outside of the range | Folds into it with less than -90 dB of its level |
| Any other line | Below -95 dB of a carrier of full scale. With 8 bits what the radio rounds is stronger than all of that |

These ways to do the first stage were compared, with a decimation of 16, 4 coefficients for each sample, and one thread of a Core i5-1135G7:

| | ns a sample | The strongest wrong line |
| --- | --- | --- |
| Moved low pass, float: **this one** | 2.1 | -95 dB |
| Oscillator, then low pass, float | 2.8 | -95 dB |
| Moved low pass, coefficients of 16 bits | 1.2 | -86 dB |
| Oscillator, then moving averages as sums without an end (CIC) | 6.9 | -84 dB |

16 bits are faster on a PC. The processor of a Raspberry Pi 4 can do two multiplications with float at the same time, but only one of those with 16 bits, so
there it should be no difference. That was not measured.

**What limits a zoom:** one transform has 0.5 s of samples at most, and at most a quarter of what the ring holds, so that nothing is written over before its
turn. With 1024 bins and the 512 MB from above that is 2.2 kHz in all channels, 2.1 Hz a bin. With 64 MB it is 8 kHz in a subchannel and 16 kHz in the full
radio. With 4096 bins it is four times that, and with 256 a quarter. If the processor could not do one update in 5 s, the limit is wider, which only happens
with many pages on a slow computer. A smaller range than that is not refused: the page gets the narrowest one, around the same middle.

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

### What a zoom costs

Zooms are in the same share as all else, so they cannot take more of the processor either. If one needs more, its updates come less often, and nothing piles up.
The event says how far they are from each other in fact, in `period`. Measured as above, with 1024 bins and a ring of 256 MB:

| One page with a zoom, 1 update a second | Of one core | Of the samples it saw |
| --- | --- | --- |
| Band 0, to 5 MHz | 10.9 % | 44 % |
| Band 0, to 100 kHz | 4.7 % | 92 % |
| Band 0, to 2 kHz | 2.8 % | all |
| Full radio, to 20 MHz | 11.0 % | 11 % |
| Full radio, to 100 kHz | 10.2 % | 80 % |
| Full radio, to 4 kHz | 9 % | 90 % |
| Four of the full radio to 4 kHz, and one page without a zoom | 11.2 % | 15 % each: one update in 2 s. The page without a zoom has one each second |

- **What it is made of,** on this PC: the filters need 2.7 ns for each sample with a zoom of 3 or 10, 1.7 with 100, 1.2 with 1000 and 1.0 with 10000. The
  transform is less than 20 % of that from a zoom of 100 on. `python3 -m dsp_coproc_python.radio_view_1_0 --benchmark` shows this for any computer.
- **On a slower computer** the largest zooms of the full radio get less than one update a second. With 4 ns a sample, 0.5 s of it are 0.12 s of the processor:
  one update in about 1.1 s. This is calculated.
- **The filters are chosen again** when one transform may take 1.5 times more or less samples than before, because pages have come or gone, or other programs
  need the processor. What has begun is finished first, if that is sooner. The speed of the filters is a mean over 10 s of their work, because it changes all
  the time when other programs run: without that, some zooms were planned again and again, and never got ready.
- **When the filters can just not keep up,** updates come at different distances: many while they follow the samples, and then none until they have begun again.

### The first spectrum of a new range

On the same PC with a ring of 128 MB, from the request to the first spectrum of 1024 bins, for 12 ranges one after the other with 0.5 s between them. That was
done twice with 1 and twice with 10 updates a second. All cores were busy with other programs, which go first:

| Width | Band 0: the four medians, and the longest | Full radio: the four medians, and the longest |
| --- | --- | --- |
| Half of the channel | 41 to 211 ms, 1.3 s | 44 to 199 ms, 0.6 s |
| A tenth of it | 36 to 150 ms, 0.3 s | 37 to 146 ms, 0.6 s |
| 100 kHz | 18 to 57 ms, 0.3 s | 42 to 225 ms, 0.3 s |
| 10 kHz | 11 to 29 ms, 0.3 s | 22 to 29 ms, 0.5 s |
| 4 kHz, and 8 kHz for the full radio | 18 to 36 ms, 0.1 s | 25 to 29 ms, 0.4 s |

On a quiet PC, with the view as it was a little earlier, no range of a tenth of the channel or less took more than 38 ms. In Chrome it was 32 to 49 ms from
letting go of the mouse until the new spectrum was there, and 67 ms at most.

- **It is paid back.** To choose the filters and to make a first spectrum, the processor works in advance: at most what the view may use in 4 s, for all pages
  together. Until that is paid back, all pages get three quarters of what they had. So `--share` is kept over some seconds: two new ranges a second took 12 % of
  one core over 16 s, and four a second 14 %. One program that asks for ranges and gives them up after 30 ms got 27 a second and took 12 %, and six of those
  together 17 to 20 %, with 120 to 140 requests a second. A page beside them kept its 10 updates a second.
- **When nothing can be lent any more,** a new range waits for its turn. That was tried with `--share 0.03`, to imitate a slower computer, with two ranges a
  second: those of 6 MHz and more had a median of 11 to 200 ms, those of 100 kHz and less 0.2 to 0.6 s, and the longest took 0.7 s. If the range changes
  faster than that, such as four times a second, most of them get no spectrum before the next one comes.
- **Old ranges leave nothing behind.** The page closes the connection of the last range before it opens the next one, and the view ends its work.

### Other numbers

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
for the wide stream), 256, 512, 1024, 2048 or 4096 bins, and 1, 2, 5 or 10 spectra a second. Anything else is a 400. Up to 8 pages at a time, then a 503, if
no place gets free within 0.3 s. One that reads too slowly misses events, and one that takes nothing for 10 s is thrown out. So is one that needs more than
10 s to send its request.

`&low=1577000000&high=1577100000` is a zoom to this range, in whole Hz. Both have to be there, or none. The range stays at its frequencies when the radio is
tuned or gets another mode. While it is not in the channel, the spectrum is that of the whole channel. For another range, close this request and send a new one.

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

- **`spectrum`:** the first one [as soon as possible](#the-first-spectrum-of-a-new-range), and then as often as asked for, if there were samples. `channel`,
  `center`, `rate`, `bins`, `time` (UTC in seconds, when the last sample was read), `seconds` (how much time of samples is in it), and `mean` and `peak` with
  one byte for each bin, in base64: `low` + `step` x byte is the level in dB.

  In a zoom, `center` and `rate` are the middle and the width of what is shown, and need not be whole numbers. `low` goes down to -150, because there is less
  noise in a narrow bin, and `step` can be up to 0.6 then. Only with `low` and `high` in the request there are

  | | |
  | --- | --- |
  | `zoom` | Whether it is a part of the channel. `false` if the range is not in the channel, or is all of it |
  | `period` | Seconds from one event to the next: 1 / `rate` of the request, or longer if the processor has no time for that |
  | `narrowest` | Hz: the narrowest range that is possible now, with these bins |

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

`python -m unittest dsp_coproc_python.test_radio_view_1_0 dsp_coproc_python.test_zoom_1_0` takes about two minutes. It checks

- the place and the level of carriers, up to both edges and with all numbers of bins, noise with a known level, a burst that only the peak shows, and lost
  samples
- programs with a radio that end, fail, are killed and come again, and that change the mode, or have another memory
- pages that never read, too many of them, wrong requests, other names and other web sites
- settings that are right, wrong, refused, or not answered, with the radio of the demonstration
- zooms in all four channels: carriers up to both ends, strong ones where they would fold, noise, gaps, a ring that is written over, other settings, a slow
  processor, and several at once. And the C code against the same in Python, and with checks of each access to memory
- the narrowest zoom with all numbers of bins and sizes of the ring, filters that are very slow, and a computer whose speed changes all the time
- a range that moves from one end of the channel to the other, with carriers at their places and always the same width, 60 ranges one after the other, and
  ranges that are given up at once: how soon they come, what they take of the processor, and that nothing of them is left

`python -m unittest software/usrp_source/test_view_1_0.py` runs it with the real `usrp_source`, and a stand-in for UHD that receives a carrier. Whatever is tuned, in
both modes, the carrier has to be at its own frequency in the spectrum. It also takes a frequency that is not possible, a radio that refuses one, another gain, the
satellites, and programs that are killed and started again.

The page has no test of its own here. By hand, it has been through all of that in Chrome, with the real programs, on a large screen and as on a phone, with
two pages at the same time and with seven tabs, and with `send_samples` and `receive_samples` beside it. The zoom was tried in the same way with scripts that
move the mouse and the fingers, with the demonstration and with `usrp_source` and its stand-in: that the frequency below the mouse stays there while and after
the range moves, in the spectrum and in all lines of the waterfall, both ends, other settings, bins and updates, and two pages with different zooms. And in 15
sizes of the window, that the plots stay where they are whatever is said above them. Not in Firefox or Safari, and not on a real phone.

With a real radio on a Raspberry Pi 4, for a few minutes each:

| | Result |
| --- | --- |
| Another center, band or mode | The new samples are there after 0.12 to 0.21 s, and the page has them at once. Another gain takes 0.02 s |
| The line at 880 MHz that the clock of the radio itself makes (22 x 40 MHz), in band 0 at two places, in band 1 and in the wide stream | Always shown at 880 MHz, to half a bin |
| The three bands | No sample lost, with a page open and with other settings all the time |
| The wide stream | 3 gaps of 33 to 89 ms in 3 minutes, with a page open. None in 25 s without one, which is too short to know if that makes a difference |
| The satellites | All that the GPS receiver on the board hears, of GPS, Galileo, BeiDou and GLONASS |

Not tried: the zoom on a Raspberry Pi or with a real radio, the memory of the KR260 (which is a device and not a file), and many days without a break.
