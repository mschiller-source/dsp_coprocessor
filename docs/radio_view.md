<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# The radio in a web browser

`radio_view_1_0` shows what a radio receives while [usrp_source](../software/usrp_source/README.md) takes its samples: spectrum and waterfall, the level of each
channel, lost samples, and what the GPS receiver on its board says. One can zoom in until two carriers with some Hz between them are two, tune the radio, and
[record](#recordings) what it receives, and look at single packets in [what was recorded](#analysis). A browser on any computer or phone in the same network is
enough.

```mermaid
flowchart LR
  radio["usrp_source"] -- "samples" --> rings[("Rings in<br/>shared memory")] --> view["radio_view"]
  radio -- "--gps" --> file["radio.nmea"] --> view
  radio <-- "--control" --> view
  view -- "HTTP" --> page["Web browsers"]
  rings --> recorder["record_samples"] --> files["SD card or<br/>file server"] --> view
  view -- "starts" --> recorder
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
  share `/dev/shm`: `docker exec -it radio bash`, and there the same commands, without the installation. Each folder of `--records` needs its own `-v` in the
  `docker run`, such as `-v /recordings:/recordings`. Otherwise it is inside of the container, and `docker rm` deletes the recordings too.
- **To another computer** the samples can go at the same time, with [send_samples](live_samples.md#over-the-network). It disturbs neither of them. After each change of a
  setting but the gain, the other side begins again by itself, if it was started with the loop that is described there.
- **512 MB for the samples** are more than the view needs. They are for `send_samples` and for recordings. For the view alone 64 MB are enough:
  `--bytes 67108864`.
- **To record,** the view also needs [places for the files](#recordings), such as `--records "SD card=/recordings,33"`.
- **With antennas at more than one connector,** `usrp_source` can know which: `--connected A-RX2=GNSS:30 --connected B-RX2=900_MHz:60 --gain 30`. The page then shows
  these names, and fills in [the gain of an antenna](#the-connector) when its connector or a preset is chosen. At the start the gain is that of `--gain`.

| Option of the view | |
| --- | --- |
| `--listen ADDRESS:PORT` | An address of this computer, as a number. `0.0.0.0` is all of them |
| `--memory PATH` | With the samples, the same as for `usrp_source` |
| `--rings FILE`, `--wide FILE` | The files of the rings, if `usrp_source` has a `--ring`. Then both are what is given there |
| `--gps FILE` | What `usrp_source --gps` writes. Without it the page has no position and no satellites |
| `--control PATH` | The socket of `usrp_source --control`. Without it nobody can change the settings, and the page does not know the gain |
| `--leases FILE` | Other programs can [borrow the radio](#borrow-the-radio). The file keeps the settings that it goes back to, also over a power cut. Needs `--control` |
| `--view-only` | Nobody can change the settings, but the page shows them |
| `--name NAME` | [Another name](#who-can-use-it) of this computer. More than once if needed |
| `--share X` | How much of [one core](#how-much-it-costs) it may take: 0.12 if not given |
| `--records "NAME=PATH,MB/s"` | [A place for recordings](#recordings). More than once if needed. Without it, there are none |
| `--recorder PATH` | The program `record_samples`: `build/software/record_samples` if not given |
| `--recorder-buffer MB` | Memory of `record_samples` between the samples and the files, for [the time in which a file server takes nothing](live_samples.md#recording). It is only taken while a recording runs. If not given, `record_samples` chooses it: 256 MB at most |
| `--download-rate MB/s` | For [downloads while a recording runs](#downloads), and for the analysis: 10 if not given. 0 lets them wait until it has ended |
| `--analysis-threads N` | How many processors [an analysis](#what-an-analysis-costs) may use, 1 to 4. If not given, all but one |
| `--benchmark` | Nothing but a table of what [a zoom costs](#what-a-zoom-costs) on this computer. It takes some seconds, and needs no radio and no other option |

**Without a radio** there is a demonstration. Its samples, antennas, position, satellites, voltages, clock correction, power saving and version are all made up, and so
are the temperatures, but for that of the computer:

```
python3 -m dsp_coproc_python.radio_view_demo_1_0 --listen 127.0.0.1:8080
```

In each subchannel, at 31 % of its rate above its center, there are two carriers that are 400 Hz from each other. In the whole spectrum they are one, with any
number of bins. In a zoom to 100 kHz or less there are two. With another connector there are carriers at other places.

`--lose 20` loses some samples every 20 s, `--fail 30` lets the radio fail after 30 s and come again after 5, and options of the view such as `--view-only` go
there. It has two places for recordings in `/var/tmp`, a slow and a fast one, and deletes them when it ends. One recording of 2 s is there from the beginning, with
packets like those of Z-Wave and with a gap. [Analysis](#analysis) shows what to do with it.

## The page

- **What is shown:** one spectrum with its waterfall below, on the same axis. With `3 subchannels` a tap on one of the three chooses it. These are the bands of
  `usrp_source --channelizer`. `Full radio` is the wide stream, with all that the radio receives.
- **Reading a value:** a mouse, a finger or the arrow keys set a marker. It jumps to the strongest frequency close by, and in the waterfall it also says when that
  was. Without a marker, or after `Escape`, the strongest frequency of all is shown. `P` puts the marker there.
- **`Waterfall`** shows the mean of each update, which is best for weak signals that are always there, or the peak, the only one that shows short signals. The marker
  there then jumps to the strongest peak.
- **Zoom:** a drag sideways over a part of the spectrum or of the waterfall shows only this part, but with [all of the bins](#zoom-and-move).
- **Tuning:** the center of the radio, that of each subchannel, the mode and the gain are typed in, and `Apply` sends them together. If only the center is typed, the
  subchannels move along with it.
- **[Presets](#presets)** fill in all of these at once, for navigation satellites, Z-Wave, Zigbee, and Wi-Fi with Bluetooth. `Apply` sends them too, so the gain
  can be changed before, and `Undo` takes all back.
- **[`Connector`](#the-connector)** is where the antenna is that the radio listens to. `Apply` sends it too, and a preset leaves it as it is.
- **When something is not possible,** the page says which values are, and all stays as it was. If the radio refuses a setting, it gets the old ones again, which
  takes some seconds.
- **The level** should be between -60 and -12 dB. Otherwise there is a hint at the subchannel and at the gain. The page does not see if a signal beside it is too strong
  for the filter of a subchannel. Then the lines of `usrp_source` say `(too large!)`.
- **`Clock correction`** takes the error of the oscillator out of the subchannels: [`GPS`](../software/usrp_source/README.md#as-if-the-oscillator-had-been-right)
  measures it all the time, and `Fixed` is a value in ppm, negative if the oscillator is too slow. It begins with what is known already. It is a setting as the
  others: `Apply` sends it, there are new samples then, and it asks before it ends a recording. A preset leaves it as it is. If it cannot be used, it is switched
  off, and says why. A new start of `usrp_source` begins with what its options say, and that is off without `--correct`.
- **`Oscillator`** is how wrong that of the radio itself is, also while it is corrected. `Full radio` always has this error, for all programs that use the samples.
- **If something is too warm, or a voltage is wrong,** the line at the top says so in all tabs. [Status](#status) has the values, and GPS.
- **More than one page** can be open. Each has its own subchannel, bins and updates, but there is only one radio: if somebody tunes it, all see that.
- **At most 5 pages and downloads together in one browser,** side by side. It makes only 6 connections to one computer, and a list or another download needs
  one too. `Analysis` needs up to two more while it looks at something. If none is left, `Apply`, `Stop` and `Delete` take 2 s longer: the page gives its own
  back for that. A page that nobody sees, in another tab or on a phone that is locked, does that after 5 s. So its waterfall has a gap then.

### The connector

The radio has two sides, RF A and RF B, with two connectors each, and it takes the samples from one of the four. The list `Connector` has them, with the names of the
antennas that [`usrp_source --connected`](../software/usrp_source/README.md#the-four-connectors) knows, such as `RF B RX2 (900 MHz)`. `Apply` sends what is chosen, alone
or together with other settings.

- **The gain:** if `--connected` has one for this antenna, it is filled in, and can be changed before `Apply`. It also goes before that of every preset. Otherwise the
  gain stays as it is: after an antenna with an amplifier, one without it would keep the low gain. So if one of them has a gain in `--connected`, give all of them one.
- **In the waterfall** there is a gap where it was changed. With the marker on a line, the page says from which connector it is: `12:03:10 UTC, RF B RX2`. At the same
  center nothing else tells two antennas apart. `Auto` chooses the colors anew.
- **`RF B only with Full radio`:** the image of the FPGA is older and makes the subchannels only from RF A. `Apply` does not send that.
- **If the list is off,** and asks if `usrp_source` is too old, the samples do not say their connector. `usrp_source`, or `send_samples` and `receive_samples` on the
  way, can be older than this, or the samples are from another program. Everything else works.

### Presets

| Button | Mode | Center in MHz | Subchannels 0, 1 and 2 in MHz | Gain in dB | What is there |
| --- | --- | --- | --- | --- | --- |
| `GNSS L1` | 3 subchannels | 1582.5 | 1575.42, 1561.098, 1601.71875 | 50 | GPS L1 and Galileo E1; BeiDou B1I; GLONASS G1 |
| `GNSS L2` | 3 subchannels | 1234 | 1227.6, 1207.14, 1245.78125 | 50 | GPS L2; BeiDou B2I and the middle of Galileo E5b; GLONASS G2 |
| `GNSS L5` | Full radio | 1191.795 | | 50 | GPS L5 and Galileo E5a at 1176.45, Galileo E5b at 1207.14 |
| `Z-Wave` | 3 subchannels | 925 | 914.2, 908.4, 916 | 70 | The channels in the USA: all in subchannel 0; 908.4 also in 1; 912, 916 and 920 also in 2 |
| `Zigbee` | 3 subchannels | 2431 | 2408, 2450, 2425 | 65 | Channels 11 and 12; 20; 15 |
| `Wi-Fi, Bluetooth` | Full radio | 2437 | | 65 | About 2409 to 2465 MHz, so Wi-Fi channel 6, and most of 1 and 11 |

- **The gain** is for an antenna without an amplifier. An active one for navigation satellites needs less: then change it before `Apply`. If `--connected` has a gain for
  the antenna, that one is filled in, and beside it is what the preset has: `preset: 50`.
- **The connector stays,** also one that is chosen but not sent yet, and the page says which one: `Filled in: Z-Wave, on RF B RX2 (900 MHz). Apply sends it to the
  radio.` If another page has changed it by then, `Apply` brings it back.
- **Satellites cannot be seen in the spectrum.** They are far below the noise. The presets are for recordings and for the receiver, and to look for disturbances.
- **Z-Wave, Zigbee and Bluetooth send only some milliseconds at a time.** The mean of a second hides that, so their buttons switch the waterfall of this page to the
  peak, and those for satellites back to the mean.
- **Shorter packets can be missing,** because the page looks at [a part of the time](#how-much-it-costs). On a Raspberry Pi 4 these are about 600 short pieces a
  second, on average one in 1.6 ms. A [recording](#recordings) has everything.
- **Lines that are always there can come from the radio itself:** the multiples of its clock of 40 MHz and of its sample rate of 61.44 MHz. Measured with a B210:
  920 and 921.6 MHz with `Z-Wave`, 1560 and 1600 MHz with `GNSS L1`, all exact to 1 Hz.
- **The 2.4 GHz band is wider than the radio:** 2400 to 2483.5 MHz. For its upper end, type 2453 as the center.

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
- **Another center or connector** does not end a zoom, as long as the range is still in the channel. Another subchannel or mode does, and so does loading the page again.

## Recordings

With `--records` the page has a panel `Record` beside the settings, a tab `Recordings` with all that was recorded, and another one, [Analysis](#analysis),
to look at it. Without it there is none of them. The view starts and stops [record_samples](live_samples.md#recording) for that, which writes the samples into files.

### Places for the files

```
make -C software/sample_ring
sudo mkdir /recordings && sudo chown $USER /recordings
mkdir /mnt/nas/radio_recordings
python3 -m dsp_coproc_python.radio_view_1_0 ... --records "SD card=/recordings,33" --records "NAS=/mnt/nas/radio_recordings,110"
```

- **The name** is what the page shows. Nobody sees the path. **The number** is how many MB a second the place takes. A choice that has more is refused. Without
  a number, nothing is, and samples are lost if the place is too slow.
- **The folder has to be there.** The view does not make it, so if the file server is not mounted, nothing gets onto the wrong disk. That only works with a
  folder inside of the share, and not with the one where it is mounted.
- **A place can be away** and come back. The page says so, and all else goes on: also a recording and downloads in other places, if it stops to answer in the
  middle of a download.

| 8 bits for I and for Q each | MB a second | 1 minute | Raspberry Pi 4 |
| --- | --- | --- | --- |
| Subchannel 0 | 30.72 | 1.8 GB | SD card, which takes 33.9 MB/s, or file server |
| Subchannel 1, 2 | 10.24, 20.48 | 0.6, 1.2 GB | The same, also both of them together |
| All three | 61.44 | 3.7 GB | Only a file server, with 1 Gbit/s |
| Full radio | 122.88 | 7.4 GB | Neither of them |

### To record

- **Choose the place, the subchannels and the length, and press `Record`.** The line above the button says how much it will be. If the place is too slow or too
  full for that, or away, it says so, and the button is off. At first all three subchannels are chosen, or only the first one that the place is fast enough for.
  With `Full radio` it is the wide stream.
- **`Until stopped`** goes on until somebody presses `Stop`, or there is no more room. The bar says how long that will be.
- **While it runs,** a bar at the top shows its time and size, what was lost, and `Stop`, in all tabs and on every page that is open. If the place is too slow for
  the moment, the bar says by how many seconds the files are behind, and from how many on samples are lost. The recording goes on when all pages are closed. There
  is only one at a time.
- **Tuning ends it,** and so does another mode or connector, because all of them make new rings. `Apply` asks first. Another gain does not end it.
- **The last 1 GB always stays free,** as the place can be the disk that the computer itself needs. What needs more room is refused, and a recording ends
  when there is no more than that left, also if something else has filled the place. Its files are right then. `record_samples --keep` looks after that itself, every
  2 s.
- **If the place does not answer** when it is stopped, the end can take long. After 10 s the button is `Stop by force`.
- **If the view ends,** the recording ends too, and its files are right. That is also so if the view is killed: `record_samples --parent` looks if it is still
  there. The next view does not know if somebody had pressed `Stop`, so the list says both.
- **A recording that somebody has started by hand** with `record_samples`, in one of the places, is in the list after about 5 s. From then on, downloads are as
  slow as during one of the page, and what it takes of its place is not there for another recording. `Apply` asks before it ends such a one too. But the page
  cannot stop it, does not know how it goes, and so does not let downloads pause when it is behind.

### The list

The tab `Recordings` has all recordings in all places, the newest first, also those that `record_samples` has made there by hand. Its address ends with
`#recordings`. While it is open, this page needs no spectra, and gets none.

- **Each file has its own link,** and [a name that says what it is](#what-a-file-is). `Description` is
  [recording.json](live_samples.md#what-is-in-the-folder), with the exact time and all places where samples are missing.
- **`Analyze`** opens a file in the tab [Analysis](#analysis).
- **`clock corrected`, or `clock not corrected`,** says if the samples have [the error of the oscillator](live_samples.md#was-the-clock-corrected). With a mouse on
  it, one sees the ppm. `clock only partly corrected: 0 to −0.4 ppm` began too early: the correction was still on its way to the value. If nothing is there, nobody
  knows. `Analysis` has the same words beside the file.
- **`RF B RX2 (900 MHz)`** is the connector, and the antenna if `--connected` had its name. Older recordings do not have it. `Analysis` has the same words beside the file.
- **`with power saving`:** the FPGA was [saving power](../software/usrp_source/README.md#power-saving), so [some weak lines](../software/usrp_source/README.md#power-saving-on-a-real-radio) can come
  from there. It is only there if it was so. Also beside the file in `Analysis`.
- **`Delete`** asks first. It deletes the samples and `recording.json`, and nobody can bring them back. If there is something else in the folder, that stays.
- **What is not there:** folders without a right `recording.json`. Nobody can get anything of them. If a place is away, the page says so.
- **With hundreds of thousands of gaps** `recording.json` can have more than 16 MB. Such a recording is in the list and can be deleted, but not downloaded.

### Downloads

**While a recording runs, they come after everything else,** so that it loses nothing:

- Only one gets something at a time, and at most 10 MB a second (`--download-rate`). If it comes from the place that is being recorded to, it gets no more than
  the recording leaves of the number of that place, but at least 1 MB a second. The others wait, and go on afterwards.
- Linux gives them only what no other program wants, of the processor and of the disk. That is always so, also without a recording.
- If the recording is more than 0.3 s behind, or if anything is lost, all of them pause for 10 s.
- **With `--download-rate 0` there are none:** the links are off until the recording has ended. A download that was on its way before waits, and goes on then.

The page says which of the two it is. Without a recording there is no limit. At most 3 downloads are on their way at a time, and the next one is refused. Those
from a place that does not answer do not count. One that was interrupted can go on where it was.

**If downloads cost samples** on the computer with the radio, `--download-rate 0` is the answer. [On a Raspberry Pi 4](#what-has-been-tried) they did not.

### What a file is

One signed byte for I, one for Q, and so on, without a header. This is `sc8`. 16 bits, as `record_samples` can write them, are sent as `sc8` too: the upper 8 of
them.

**The name says all that it takes to use it:** `2026-12-29_122807Z_1575.420MHz_15.36MSPS_A-RX2.sc8` begins on 2026-12-29 at 12:28:07 UTC, its center is at 1575.42
MHz, it has 15.36 million samples a second, and it is from the connector RF A RX2. The connector is only there if the recording says it. The time is that of the first
sample, by the clock of the computer with the radio, without the part of a second. All files of a recording begin at the same instant.

**The time is only as right as that clock.** A Raspberry Pi has none that goes on without power, so away from a network, as in a car, it can be wrong by any amount.
The list says so if no time server had set it, and [`utc_remark`](live_samples.md#what-is-in-the-folder) how exact it was if one had.

```
import numpy as np
raw = np.fromfile("2026-12-29_122807Z_1575.420MHz_15.36MSPS_A-RX2.sc8", np.int8, count=2 * 15_360_000)     # the first second
samples = raw.astype(np.float32).view(np.complex64) / 128
```

`offset=` goes to a later part, in bytes: 2 for each sample. A whole file at once needs 9 times its size in memory, which is 17 GB for a minute of subchannel 0.

`2026-12-29_122807Z_recording.json` has the exact time and [where samples are missing](live_samples.md#what-is-in-the-folder). There they are zeros in the
files. The names in it are those of the downloads. So with all files in one folder, and this one renamed to `recording.json`, the receiver takes them [as a
recording](live_samples.md#using-it).

## Analysis

This tab shows a recorded file as a waterfall, with time from top to bottom, and above it an FFT. One can zoom in on both axes, from the whole recording to
one packet of some milliseconds, and a click shows the FFT of any moment. It looks at all samples, not only at a part of them as `Live` does. It only reads: the
file stays as it is.

### From a recording to a packet

The [demonstration](#how-to-start-it) has a recording for this. All numbers here are from it:

1. In `Recordings`, press `Analyze` at the file with 912.000 MHz. The waterfall shows all of its 2 s and 15.36 MHz. The short bright dashes at 908.42 and 916
   MHz are packets. The long lines are carriers, and the gray bar at 1.4 s is a gap.
2. Draw a box around the dash at 916 MHz and 0.45 s. The sides of the box say how long and how wide it is. Let go, and the box fills the plot.
3. There are two packets, a long and a short one. Draw a box around the long one, some 15 ms high and 300 kHz wide. It lasts from 0.4425 to 0.4486 s, and is
   about 120 kHz wide. In its first 0.8 ms there are three lines, 50 kHz from each other. There, ones and zeros come in turns, 100 000 a second.
4. Click on the packet. The plot above is now the FFT of this moment, with its time and its strongest frequency.
5. `Back` leads to the view before, and `All` to the whole file.

**To measure something without a zoom,** draw the box and press `Escape` before you let go.

### Mouse, fingers and keys

| | Mouse | Fingers | Keys |
| --- | --- | --- | --- |
| Zoom to a part | Draw a box around it in the waterfall | The same, with one finger | |
| Only the time, or only the frequencies | Drag up or down, or sideways. A drag sideways over the FFT works too | The same | `T`, `F`: half of it. With `Shift` twice as much |
| In and out | The wheel for the time, with `Shift` or over the FFT for the frequencies | Two fingers, up and down for the time, sideways for the frequencies | `+`, `-` for both |
| Move | `Shift` and drag, or `Drag: Move` | Two fingers, or `Drag: Move` | `Page up` and `Page down` for the time, `,` and `.` for the frequencies |
| FFT of a moment | Click on it | Tap | `P`: the strongest signal. Arrow keys go on by a row or a column, with `Shift` by 10 |
| FFT of all that is shown | `Remove marker` | Tap on the marker | `Escape` |
| One step back, or all | `Back`, `All` | `Back`, `All` | `Backspace`, `0` |

The buttons `-` and `+` for `Time` and for `Frequency` do the same as `T` and `F`. To zoom in, they put the marker into the middle. Without a marker, they keep the
middle of what is shown. The wheel zooms around the mouse instead. The keys need the focus on the plots: `Tab`, or a click there.

- **A click goes to what is close by** if that is at least 10 dB stronger, because a packet can be a dot of two pixels. After a zoom, the marker moves to the
  strongest place of what the dot has become.
- **A click on the FFT** chooses the frequency: at the time of the marker, or else at the time when it was strongest.
- **If the marker is not in view,** the FFT is still that of its moment, for all frequencies that are shown.
- **Another file of the same recording** keeps the time, and the frequencies as far as it has them.
- **The address of the page** has the file and what is shown. So a link to it shows the same, but without the marker.

### What the choices mean

- **`FFT`** is the length of the piece of time that one FFT sees, as in `1024: 67 µs, 15 kHz`. A short one shows when something was, a long one at which
  frequency: never both, as one is 1 divided by the other. `Auto` takes about one bin for each column of the picture. In a zoom to a short time it takes fewer
  points, so that the picture is as sharp in time as in frequency.
- **`but each FFT sees 17 ms`**: this FFT is longer than the time that is shown, or than the row of the marker. So it also has signals that were a little before or
  after it. A shorter FFT has less of them.
- **`Strongest`** is the frequency with the highest level. It has only the digits that are known: with 15 kHz a bin that is to about 1 kHz.
- **`Waterfall`**: `peak` has the highest level of all FFTs in a row. So a packet of 2 ms can be seen in a row of 80 ms. `mean` has their average, which is
  better for weak signals that are always there.
- **`Colors`**: `Auto` follows the noise in what is shown. The bar beside the FFT says which color is which level.
- **The levels** are those of [the spectrum in Live](#what-the-numbers-mean).
- **Gray** is a gap: the radio or the recorder has lost these samples. In a zoom, there can be something at all frequencies right beside it. That is the edge of
  the gap in an FFT, and no signal.
- **Right beside a gap, and at both ends of the file,** a packet of an eighth of an FFT or more is as bright as elsewhere. One of a sixteenth is 10 dB weaker, and
  a shorter one can be missing. So can one between two gaps that are less than a quarter of an FFT apart. A shorter FFT shows them.
- **`Looked at 38 % of the samples`**: the first picture comes from short pieces of each row, and then there are better ones until all samples were used. A
  packet can be missing until then.

### What an analysis costs

It uses all processors but one, at most 4 (`--analysis-threads`), and Linux gives it only what no other program wants. That is not in `--share`. The live view
can lose some spectra meanwhile. At most two pictures are made at a time, for all pages together. Another one waits for 5 s, and then the page says so. If 16 wait
already, it says so at once. How fast somebody takes a picture does not matter to the others, but a browser that takes nothing for 10 s is thrown out.

**While a recording runs, it comes last,** in the same line as [the downloads](#downloads): one thread, at most `--download-rate`, and a pause when the
recording is behind. So a long analysis also holds up the downloads that have begun after it, and the other way round. With `--download-rate 0` there is none
until the recording has ended.

On a Raspberry Pi 4 with 3 threads, which is what it takes if nothing else is given, while the radio was running. The file was on a file server, 20 s with
15.36 MSPS, and Linux had nothing of it in its memory. With 800 rows and 1200 columns:

| What is shown | First picture | All samples |
| --- | --- | --- |
| All 20 s, 15.36 MHz | 0.5 s | 9.3 s |
| All 20 s, 200 kHz | 0.9 s | 8.4 s |
| 1 s, 15.36 MHz | 0.5 s | 1.5 s |
| 0.1 s, 15.36 MHz | 0.4 s | 0.9 s |
| 10 ms, 200 kHz | | 0.12 s |

- **The live samples lost nothing** meanwhile: three subchannels, 25.6 MSPS together, with the processors 87 % busy.
- **During a recording** of all three subchannels to the same file server, the 20 s took 33 s, and the first picture 1.2 s. The recording had all of its samples.
- **Between 0.05 and 1 s, the number of rows decides,** not the number of samples: Python needs about 1 ms for each row there.
- **On a PC** with a Core i5-1135G7 and 4 threads, and the file in the memory of Linux, all of the 20 s take 0.8 s, and the first picture 0.07 s. That is with
  247 rows and 1334 columns.
- **262144 points for a long time are slow** on the Raspberry Pi: 40 % of the 20 s after 16 s.
- **Memory:** 4 to 6 MB for the usual picture. The most that can be asked for took 41 MB with 2 threads and 58 MB with 4, measured on the PC. After 2400 usual
  pictures that were given up, the view had 47 MB, as after the first 200.
- **A recording with very many gaps:** `recording.json` is read once for all pictures of a file. With 600 000 gaps, 20 zooms one after the other took 200 MB at most
  on the PC. The gaps of the last two files stay in the memory, 16 bytes for each.
- **If other programs need all processors, the page waits too.** Linux gives an analysis no processor then, but it can have the lock of Python, which all others need.
  With the whole view on one core beside a program that never rests, only 7 of 20 spectra came during one analysis, and 9 of 20 during two. Other answers took 2 s,
  and 5 s at most. Two [downloads](#other-numbers) made no difference there. With free processors, or while a recording runs, there is no such effect.
- **What is not known:** the time from an SD card.

## Status

The last tab has what nobody needs to look at a spectrum. Its address ends with `#status`. While it is open, this page gets no spectra.

- **Temperatures and voltages.** Those of the FPGA also have the lowest and the highest value since its image was loaded. What is outside of its limits has a word
  below it, such as `too warm`. If it is so now, the line at the top says it too, for at least 10 s. If it was only so once, there is nothing but this word. Neither is
  there for a voltage that is [`a little high`](#a-voltage-that-is-a-little-high).
- **From 75 °C of the FPGA on** it says `Power saving can be switched on` below its temperature, if it is off and this radio can do it. Nothing switches by itself. The
  line at the top only comes above 85 °C.
- **`FPGA image`** is the version of the image in the radio, to compare it with that of the file. `with changes`: some files were not as in the commit. An image from
  before there were versions has none.
- **[`Power saving`](../software/usrp_source/README.md#power-saving)** lets parts of the FPGA stand still while they have nothing to do. It is off at first, because the
  board gives [more voltage](#a-voltage-that-is-a-little-high) when the FPGA needs less power. So it is for when the FPGA gets too warm. It can also make weak lines in
  the spectrum. `Apply` sends what is chosen. As with the settings in `Live`, there are new samples then, and it asks before it ends a recording. What is typed in `Live`
  stays there. While something else is chosen than what the radio has, `now off` or `now on` is beside it. If this radio cannot do it, there is nothing to choose, and
  it says why. A new start of `usrp_source` begins with what its options say, and that is off without `--power-saving on`.
- **`Clock correction`** is what it does now. It is chosen in `Live`. The gears `fast` and `slow` are
  [those of `usrp_source`](../software/usrp_source/README.md#as-if-the-oscillator-had-been-right). Without pulses for 30 s, as in a tunnel, the last value stays, and it
  says so. `GPS says` is from now, and `Last from GPS` can be old: also from the file of `--correction-memory`, or because the server has no `--gps` to know better.
- **GPS:** position, height, speed and time, and all satellites by system with their strength, and if they are used, only tracked, or only in view.

| | Limits | From |
| --- | --- | --- |
| FPGA | 0 to 85 °C | DS182 v2.17, table 2: the junction of a part of the commercial grade (C). Nobody can read the grade of a part, and this is the lowest upper limit. E and I may have 100 °C |
| `VCCINT`, `VCCBRAM` | 0.97 to 1.03 V. Below 1.08 V it is only [`a little high`](#a-voltage-that-is-a-little-high) | The same table: -1, -2, -3, and -2LE with 1.0 V. A -2LI, or a -2LE with 0.9 V, would need others |
| `VCCAUX` | 1.71 to 1.89 V | The same table |
| Radio chip | Up to 110 °C | AD9361 data sheet, revision F, table 11: the highest temperature of its junction. The 85 °C there are for the air around it |
| Computer | Up to 80 °C on a Raspberry Pi, otherwise none | From there on it makes its processor slower: "Frequency management and thermal control" in its documentation. For a PC 80 °C are nothing special |

The sensors are not exact either. Those of the FPGA can be wrong by 4 °C and by 1 % (DS182, XADC): 0.965 V can be 0.97 V.

### A voltage that is a little high

A `VCCINT` or `VCCBRAM` between 1.03 and 1.08 V is normal for the B210 with a Kintex-7 that was tried: the board gives more voltage when the FPGA needs less power.
Both were 1.008 V with the subchannels and 1.028 V with the full radio, and for a moment up to 1.059 V when the radio was opened. With `Power saving` it is more, and
that is why it is off if nobody asks for it: 1.024 V with the subchannels and 1.042 V with the full radio, so this tab says `a little high` there.

DS182 recommends at most 1.03 V (table 2), and 1.1 V is the absolute maximum (table 1). So this tab says `a little high`, at the value of now and at the highest one.
From 1.08 V on it is `too high`, and only then the line at the top says so. As the sensor can be wrong by 1 %, 1.08 V can be 1.09 V. That is still below the
absolute maximum.

## Who can use it

**There is no password, and nothing is encrypted.** Everybody in the same network who opens the page

| | |
| --- | --- |
| sees | the spectrum, the settings, the temperatures and which image the FPGA has, and with `--gps` where the antenna is, to some metres, and the satellites |
| gets, with `--records` | all recordings in these places. **Those of navigation satellites show where the antenna was,** also without `--gps` |
| can change, but not with `--view-only` | the connector, the frequencies, the mode, the gain, the clock correction and power saving, and borrow the radio with `--leases`. That interrupts the samples for all programs that use them |
| can do with `--records`, but not with `--view-only` | record, stop a recording of somebody else, and delete recordings |
| cannot | get other files, see their paths, or see who else looks |

So this is for a network at home where you trust everybody, and never for a port that can be reached from the internet. From elsewhere, use a tunnel such as
WireGuard. If others should not see the place, leave `--gps` and `--records` out, here and not at `usrp_source`.

Web sites that somebody in this network looks at cannot use it:

- **They cannot change the settings, record or delete.** A change has to come as `application/json`, and a browser says from which site it is. If that is
  another one, it is refused.
- **They cannot read along.** A name of their own that leads to the address of the radio would make a browser believe that this is their site. So the view only
  answers to an address, `localhost`, the name of the computer with or without `.local`, and the names of `--name`.
- **They can let a browser ask** for the list or a file, as with a picture, but do not get what comes. Over `http://` a browser does not tell the view from where that
  was, so it cannot refuse it.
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
- **Recordings, downloads and [analyses](#what-an-analysis-costs)** come on top of `--share`: their time does not count for the spectra. On the PC, a download
  without a limit takes 18 % of a core with 400 MB a second. With 110 MB a second, as over a network of 1 Gbit/s, it is 3 %, or 15 % for a file with 16 bits,
  which has to be converted. A file is never in memory as a whole.
- **If the computer has nothing left for downloads, they can hold up the page.** They come last, and Python lets only one thread at a time go on, also if that one
  has to wait for the processor. This was measured on the PC with the whole view on one core, beside a program that never rests, and three downloads with 110 MB a
  second together. With files of 8 bits, 70 and 69 of 70 spectra came in two runs, but only 10 in a third one, when the PC had more to do (24 without a download). With
  16 bits only 4 to 6 came, with up to 3 s between them, and an answer took up to 1.4 s. The page only makes files with 8 bits. While a recording runs all downloads
  are slow: then 102 to 116 of 120 came, also with 16 bits. Samples are not lost by that, as they are recorded by another program.

## What a browser gets

For other programs that want the same. Errors are JSON with `error`, a text for a human.

`GET /` is the page, with `/radio_view_1_0.css` and `.js`, and the same for `/recordings_1_0`, `/analysis_1_0` and `/status_1_0`.

`GET /events?channel=0&bins=1024&rate=1` are [server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html): channel 0 to 2 (all the same
for the wide stream), 256, 512, 1024, 2048 or 4096 bins, and 1, 2, 5 or 10 spectra a second. `spectra=0` leaves them out, and all other events still come. Anything
else is a 400. Up to 8 pages at a time, then a 503, if no place gets free within 0.3 s. One that reads too slowly misses events, and one that takes nothing for 10 s is thrown out. So is one that needs
more than 10 s to send its request.

`&low=1577000000&high=1577100000` is a zoom to this range, in whole Hz. Both have to be there, or none. The range stays at its frequencies when the radio is
tuned or gets another mode. While it is not in the channel, the spectrum is that of the whole channel. For another range, close this request and send a new one.

- **`radio`:** at once, when something changes, and every second.

  | | |
  | --- | --- |
  | `running`, `problem` | Whether samples come, and a text if something is not as it should be. Else `null` |
  | `mode`, `rate`, `bits` | `bands` or `wide`; Hz of the wide stream; bits of the radio for I and for Q each |
  | `connector` | `now`: `A-TXRX`, `A-RX2`, `B-RX2` or `B-TXRX`, that of the samples. `all`: a list of those that the radio has. `bands_on_b`: whether its FPGA can make the bands from RF B, `null` if nobody knows. `connected`: the antennas, as in `{"A-RX2": {"name": "GNSS", "gain": 30}}`, with `null` for a gain that nobody has given. A `_` in a name is for a space. Without `--control` there is only `now`, `all` is `null` and `connected` is empty. `null` for all of it if the samples do not say their connector, as those of an older `usrp_source`, or if there are none and `usrp_source` does not say it |
  | `center`, `bands`, `gain` | Hz, a list of three Hz, and dB. `null` without `--control`, or if nothing answers there. `bands` is there in both modes |
  | `gain_range`, `center_range` | `[least, most]`, or `null` as above |
  | `control`, `changing` | Whether settings can be changed, and whether a change is on its way |
  | `correction` | Of the clock: `mode` (`off`, `gps` or `fixed`; with `wide`, for when the bands come back), `there` (whether this radio can do it), `ppm` in use, `gear`, `seconds` of GPS that it stands on, `known_ppm` and `known_seconds` (what GPS says, also while it is off), and `most`, the ppm that are possible. What is not known is `null`, and so is all of it if `usrp_source` is older than this |
  | `power_saving` | In the FPGA: `on`, and `there` (whether this radio can do it, `null` if nobody knows). `null` if `usrp_source` is older than this |
  | `channels` | For each ring `center`, `rate`, `level` (dB, `null` if it is not known yet), `lost` (seconds) and `gaps`. Empty before the first program |
  | `seconds` | Of samples since the rings were made |

- **`spectrum`:** the first one [as soon as possible](#the-first-spectrum-of-a-new-range), and then as often as asked for, if there were samples. `channel`,
  `center`, `rate`, `connector` (of these samples, or `null`), `bins`, `time` (UTC in seconds, when the last sample was read), `seconds` (how much time of samples is
  in it), and `mean` and `peak` with one byte for each bin, in base64: `low` + `step` x byte is the level in dB. After the first one with another
  connector, each `radio` names that one too.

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
- **`status`:** at the start, and when something in it changes, but not more than once a second. How warm the radio and this computer are, the voltages in the
  FPGA of the radio, and which image it has. Each of the four parts has a `state`:

  | | |
  | --- | --- |
  | `radio` | `temperature` of the radio chip |
  | `fpga` | `temperature` of the FPGA in the radio, and the voltages `vccint`, `vccaux` and `vccbram` |
  | `version` | The image of this FPGA: `text` (lines, the first one is its name), `made` (as `2026-12-28T12:34:56Z`), `commit` (8 digits) and `changed`, whether some files were not as in the commit. Without a commit both are `null` |
  | `computer` | `temperature` of the processor in the computer with this server, and `slows_down`: the degrees Celsius from which on it makes itself slower, 80 on a Raspberry Pi, or `null` if nobody knows |

  Temperatures and voltages are `now`, `lowest` and `highest`, in degrees Celsius with one digit after the point, and in volts with three. Only the
  FPGA has the lowest and the highest: since its image was loaded, also over a new start of the program with the radio. All names are always there, and what is not
  known is `null`. The state says why:

  | `state` | |
  | --- | --- |
  | `known` | |
  | `waiting` | Not known yet, or not at the moment: the radio does not answer, or what it says cannot be |
  | `none` | This radio, this image or this computer cannot say it. That stays so until the radio is opened again or its program begins again. An image that was made without a version is one of them |
  | `old_program` | `usrp_source` is older than this, and has to be compiled again |
  | `away` | No program with a radio answers |
  | `no_control` | The server runs without `--control` |

  The server looks every second whether the program with the radio is still there, and asks it every 5 seconds for new values, or every second until it
  knows all of them. When it ends, nothing of what it said stays.
- **`recording`:** at once, when something changes, and every second while a recording goes on. Only with `--records`.

  | | |
  | --- | --- |
  | `allowed` | `false` with `--view-only` |
  | `running`, `phase` | Whether one is on its way, and if it `begins`, `runs` or `ends` |
  | `place`, `folder`, `channels`, `wanted`, `rate` | What was asked for: `channels` is a list of 0 to 2, or `["wide"]`, `wanted` in seconds, or `null` without an end. `rate` in MB/s |
  | `seconds`, `bytes` | What is in the files, to about half a second |
  | `lost_by_radio`, `gaps`, `lost_by_recorder` | Seconds, their number, and seconds that the place was too slow for |
  | `behind`, `holds` | Seconds that the files were behind the rings, at most in the last second, and what the rings hold. When both are the same, samples get lost |
  | `last` | The result of the last one: most of the above, with `state` (`complete`, `stopped` or `failed`), `reason`, and `ended`, the UTC in seconds |
  | `places` | For each `name`, `there`, `problem`, `room` (bytes that a recording can have there), `rate` (MB/s, or `null`), and `others`, the MB/s of recordings there that were started by hand |
  | `keep`, `download_rate` | Bytes that always stay free, and MB/s for downloads while a recording runs, 0 if there are none then |
  | `list` | A number that is another one when there is something new at `/recordings` |

`POST /set` changes settings, with `Content-Type: application/json`:

```
curl -H 'Content-Type: application/json' -d '{"center": 1582.5e6, "bands": [null, 1561.098e6, null], "gain": 50}' http://192.0.2.1:8080/set
```

All of `connector` (such as `"B-RX2"`), `mode`, `center`, `bands`, `gain`, `correct` (`off`, `gps` or `fixed`), `ppm` and `power_saving` (`true` or `false`) can be left
out or `null`. It answers `{"ok": true}` when the new samples come. 400 says that a value is not possible, 403 that nobody may change something, or that another web
site asks, and 409 that the radio has refused it, does not answer, or is busy with another change.

**Recordings,** only with `--records`. The errors are the same, with 404 for what is not there, and 503 for a place that does not answer, too many downloads, or none
because of a recording:

| | |
| --- | --- |
| `POST /record` | `{"place": "NAS", "channels": [0, 1, 2], "seconds": 60}` begins one, and answers with its `folder` when samples come into the files. `seconds` can be `null`. `{"stop": true}` ends it. If it hangs, a second one after 10 s kills it |
| `GET /recordings` | `recordings`, the newest first, and `away`, the places that are not there. Each recording has `utc`, `clock_set` (`false` if no time server had set it), `seconds`, `state` (also `running`, or `interrupted` after a loss of power), `reason`, `problem`, what is lost, [`clock_correction`](live_samples.md#was-the-clock-corrected) or `null`, [`power_saving`](live_samples.md#what-is-in-the-folder) (`true`, `false` or `null`), `connector` and `antenna` (such as `B-RX2` and `900_MHz`, or `null`), and `files` with `channel`, `center`, `rate`, `bytes`, `name` and `url` |
| `GET /recordings/PLACE/FOLDER/FILE` | A file, at the `url` from the list. With `Range` for a part of it. `HEAD` answers the same without the file. The text of an error is in the header `Problem` then, with `%20` and so on |
| `DELETE /recordings/PLACE/FOLDER` | Deletes a recording. `kept` says if other files are in the folder |

```
curl -H 'Content-Type: application/json' -d '{"place": "NAS", "channels": [0], "seconds": 10}' http://192.0.2.1:8080/record
curl http://192.0.2.1:8080/recordings
curl -OJ http://192.0.2.1:8080/recordings/NAS/2026-12-29_122807Z/samples-0.sc8
```

**A waterfall of a recorded file,** also only with `--records`:

```
curl -o picture 'http://192.0.2.1:8080/analysis/NAS/2026-12-29_122807Z/samples-0.sc8?first=0&count=15360000&rows=500&columns=1000'
```

The address is the `url` of the file in the list, with `/analysis/` instead of `/recordings/`. All values are whole numbers:

| | |
| --- | --- |
| `first`, `count` | The time, in samples of the file: where it begins, and how long it is. At least 64, or 1 if there is only one row |
| `low`, `high` | The frequencies in Hz. Cut to the channel. All of it if they are left out |
| `rows`, `columns` | Of the picture: 1 to 2048, and 16 to 4096 |
| `points` | Samples of one FFT, a power of 2 from 64 to 262144. 0, or left out: the view chooses |

The answer has one or more complete pictures, each better than the one before, and ends with the connection. If it ends without a picture that is `done`,
something went wrong. A picture has 4 bytes with the length of a JSON text, the lowest one first, then this text, then `rows` x `columns` bytes for the mean, and
as many for the peak. The first row is the earliest one, and the first column the lowest frequency. `low_level` + `step` x byte is the level in dB. In the JSON
there are also

| | |
| --- | --- |
| `first`, `count`, `rows`, `columns` | As asked for |
| `frequency`, `column` | Hz: the middle of the first column, and from one to the next |
| `points`, `transform` | Samples of one FFT, and its length with the zeros behind them |
| `seen`, `done` | Which part of the samples was looked at, 0 to 1, and if this is the last picture |
| `each` | FFTs in a row when it is done, about. 1: exactly one in each row |
| `missing` | `[first row, count]` of rows that are in a gap from their beginning to their end. Their bytes mean nothing |
| `slow` | Whether a recording that runs holds it back |

If a row is not longer than half an FFT, there is one FFT for each row, around its middle. Otherwise a row has all FFTs that have their middle in it, and each
overlaps half of the next one. Between two gaps they begin anew. At both ends of such a piece there is one more FFT of a quarter of the samples, and a piece that
is shorter than an FFT has one of its own length. All of them have the same level for noise. One row that is as long as one FFT gets only this one. The errors
are those of recordings, with 409 for one that still runs, and 503 also if two others are on their way.

## Borrow the radio

With `--leases FILE`, another program can take the radio for a while, and afterwards it goes back to what it was. So a program that waits for one packet
a day does not need a radio of its own. `POST /lease` asks for it, with `Content-Type: application/json`:

```
curl -H 'Content-Type: application/json' http://192.0.2.1:8080/lease -d '{"name": "packets", "priority": 10, "seconds": 30,
    "settings": {"center": 868e6, "bands": [865e6, 868.3e6, 872e6], "gain": 60}}'
```

| | |
|---|---|
| `name` | of the program. The page shows it. A program with the same name takes the place of the old one |
| `priority` | 1 to 99. The highest has the radio, and of two with the same number the one that came first |
| `seconds` | 5 to 3600: how long this request counts. **Ask again before that**: a program that has ended gives the radio back that way |
| `settings` | some of `mode`, `connector`, `center`, `bands` and `gain`, as for `POST /set`. All others are those of before |

The answer has the `state`: `active` (the radio is set) or `waiting`, and `why`. A program that waits gets the radio by itself as soon as it can, and
one that had to give it up gets it again. `{"name": "packets", "release": true}` ends it. `GET /leases` shows all of them.

**Whoever uses the page comes before every number.** A change of a setting, or anything with the recorder, takes the radio from the program at once. It
can have it again 30 minutes after the last time. Nothing is taken or put back while a recording runs. An open page alone does not keep others away, but
it shows who has the radio, and the button **Take the radio back** brings back the settings of before. If you have interrupted a program, the page says so.

A change over the control socket of `usrp_source`, past this program, counts as done on purpose: it stays, and the lease is interrupted.

In Python, `Borrowed` in [radio_lease_1_0.py](../dsp_coproc_python/radio_lease_1_0.py) asks again by itself:

```python
with Borrowed("http://192.0.2.1:8080", "packets", 10, {"center": 868e6, "gain": 60}) as radio:
    radio.wait(3600)          # True as soon as the radio is set. radio.active says whether it still is
```

## What has been tried

`python -m unittest dsp_coproc_python.test_radio_view_1_0 dsp_coproc_python.test_zoom_1_0` takes about two minutes. It checks

- the place and the level of carriers, up to both edges and with all numbers of bins, noise with a known level, a burst that only the peak shows, and lost
  samples
- programs with a radio that end, fail, are killed and come again, and that change the mode, or have another memory
- pages that never read, too many of them, wrong requests, other names and other web sites
- settings that are right, wrong, refused, or not answered, with the radio of the demonstration
- all four connectors, a radio with only two, an older image, an older program, samples that do not say their connector, and none of `--control`. And when somebody
  else changes the connector, that no page gets new samples with the old name, also in a zoom
- zooms in all four channels: carriers up to both ends, strong ones where they would fold, noise, gaps, a ring that is written over, other settings, a slow
  processor, and several at once. And the C code against the same in Python, and with checks of each access to memory
- the narrowest zoom with all numbers of bins and sizes of the ring, filters that are very slow, and a computer whose speed changes all the time
- a range that moves from one end of the channel to the other, with carriers at their places and always the same width, 60 ranges one after the other, and
  ranges that are given up at once: how soon they come, what they take of the processor, and that nothing of them is left

`python -m unittest dsp_coproc_python.test_recordings_1_0` takes about a minute too, with the real `record_samples` and a tenth of the rates of the radio. It
checks

- that a downloaded file has the samples that were in the ring, also with 16 bits, with gaps, and in parts
- recordings that end by themselves, are stopped, or end because the radio is tuned, the disk is full, or the view ends or is killed
- recordings that were started by hand
- damaged and foreign folders, links, and addresses that try to get to other files
- a place that is away, and one that does not answer, also in the middle of a download: the page, the other place and the end of the view do not wait for it
- downloads during a recording: how fast they are, whose turn it is, the pause after a loss, none at all with 0, those that were on their way before, and that
  Linux gives them the lowest priority
- too many downloads, those that take nothing, other web sites, and `--view-only`

`python -m unittest dsp_coproc_python.test_analysis_1_0` takes about a minute as well. It checks

- all pictures against the same with numpy: all lengths of an FFT, 8 and 16 bits, narrow ranges, gaps, and the ends of the file
- that no sample is left out but those between two gaps close to each other, that no FFT counts twice, and that a short burst is as bright between two rows, or
  beside a gap, as elsewhere
- carriers and packets: their place, up to both ends in time and frequency, and their level, which is that of the live view
- wrong requests, three at once, and many, browsers that go or take nothing, deleting, a disk that fails, and a place that does not answer
- a recording that begins in the middle of an analysis
- the C code with checks of each access to memory, and the recording of the demonstration

With the demonstration on a PC, all three subchannels with the full rate went onto a disk for 10 s each time, and no sample was lost, neither without downloads nor
with one or three of them from the same disk. The files were at most 0.3 s behind in all three cases. With downloads that were not limited, but still had the lowest
priority, they were up to 0.7 s behind.

`python -m unittest dsp_coproc_python.test_radio_status_1_0` takes 20 s and checks the event `status`: when each page gets it, and programs with a radio that know
all of it, that are older or have an older image, that end while they are asked, that are replaced within a second, that never answer, or that talk nonsense.

`python -m unittest software/usrp_source/test_view_1_0.py` runs it with the real `usrp_source`, and a stand-in for UHD that receives a carrier. Whatever is tuned, in
both modes, the carrier has to be at its own frequency in the spectrum. It also takes a frequency that is not possible, a radio that refuses one, another gain, the
satellites, temperatures and versions, also of another image after the radio was opened again, and programs that are killed and started again. And it switches the
correction of the clock and power saving on and off, and looks at what each recording says about them. With a carrier of its own at each connector, every spectrum has to
show the one of the connector that it names, before, while and after another one is chosen, in both modes.

The page has no test of its own here. By hand, it has been through all of that in Chrome, with the real programs, on a large screen and as on a phone, with
two pages at the same time and with seven tabs, and with `send_samples` and `receive_samples` beside it. The zoom was tried in the same way with scripts that
move the mouse and the fingers, with the demonstration and with `usrp_source` and its stand-in: that the frequency below the mouse stays there while and after
the range moves, in the spectrum and in all lines of the waterfall, both ends, other settings, bins and updates, and two pages with different zooms. And in 15
sizes of the window, that the plots stay where they are whatever is said above them. Also
recording, with the same stand-in for UHD: each file that Chrome has saved had the samples of the disk, and the carrier was where the center and the rate in its
name say. Not in Firefox or Safari, and not on a real phone.

The analysis was tried in Chrome too, with the demonstration and with a real recording of 20 s of Z-Wave: mouse, wheel, keys and fingers, four sizes of the
window, light and dark, and phones held sideways. Three packets were compared with a separate calculation in numpy, at four depths of the zoom, from 20 s to 10 ms: all were at the right
time and frequency, to a quarter of a row and of a column. The box, the marker and the marks of the axes are at the right pixel, also with 1.25, 1.5 and 2 pixels
of the screen for each of the page. A script did 1700 random things one after the other, such as boxes, the wheel, keys and other files, and after the last changes 470
more. Every few of them a new page with the same address had the same waterfall, pixel by pixel. With a made recording, the frequency that the page names for a
carrier was right to a tenth of a bin or to its last digit, in all of 48 cases from 1 s to 20 µs and with 8 and 16 bits.

The tab `Status` and the choice of the correction were tried in Chrome with a made-up server: 20 states, such as an old image, an old program, no radio and values
outside of their limits, in five sizes of the window from 320 to 1440 pixels, light and dark. And with the demonstration, and with `usrp_source` and its stand-in: from
the fast gear to the slow one, a fixed value, off, the full radio and back, and a recording with each of them.

With `Power saving` and `a little high` it was tried again, in 32 states and ten widths of the window. The change itself was tried at 1440 pixels: applied, refused,
made by another page, with the arrow keys and Enter, without a connection, with the full radio, and while a recording ran, which the change ended or not. With the
demonstration too, but not with a real radio.

The choice of the connector was tried in Chrome in the same way, at 1440, 390 and partly 320 pixels: alone, with a preset, with the gain of an antenna, refused, changed by
somebody else while something was typed here, while a recording ran, and in the waterfall with and without a zoom. With the demonstration, with radios as in the list
above, and with `usrp_source` and its stand-in. Not with a real radio.

With a real radio on a Raspberry Pi 4, for a few minutes each:

| | Result |
| --- | --- |
| Another center, band or mode | The new samples are there after 0.12 to 0.21 s, and the page has them at once. Another gain takes 0.02 s |
| The line at 880 MHz that the clock of the radio itself makes (22 x 40 MHz), in band 0 at two places, in band 1 and in the wide stream | Always shown at 880 MHz, to half a bin |
| The three bands | No sample lost, with a page open and with other settings all the time |
| The wide stream | 3 gaps of 33 to 89 ms in 3 minutes with a page open, and 1 gap of 30 ms in 90 s with three pages. None in 60 s without one, which is too short to know if that makes a difference |
| The satellites | All that the GPS receiver on the board hears, of GPS, Galileo, BeiDou and GLONASS |
| Zoom: three pages, with the whole of band 0, 100 kHz of it, and 5 kHz of band 2, each with 5 updates a second | 14 % of one core, and no sample lost. The first spectrum of each after 0.2 to 0.3 s. The page with 5 kHz gets about one update a second |
| The same with the wide stream | 5, 2.8 and 0.4 updates a second, up to 3.6 s apart |
| The three bands onto a file server for 8 minutes, with these pages open and two downloads from the same place | Nothing lost, and at most 0.04 s behind. The page with 5 kHz had one update in 2 s, and once none for 5.7 s |
| The three bands onto a file server for 4 minutes with three downloads, and for 90 s with three that were on their way with full speed before | Nothing lost, and at most 0.07 s behind. One download at a time, with 6 to 9 MB/s |
| The clock correction from `GPS` to `Fixed` and `Off`, and a recording of 4 s with each of the first two | Nothing lost, and each recording says what corrected it, with its ppm |
| The three bands onto a file server for 30 s, during an analysis of another recording | Nothing lost |
| Band 0 onto the SD card for 150 s with one download from it, and for 90 s with three | Nothing lost, and at most 0.16 s behind. The downloads had 1.5 to 2.3 MB/s together, which is what the card has left |

The filters of a zoom need 5 to 19 ns a sample there. So a spectrum of the full radio with 6 Hz a bin takes 54 ms of one core.

Not tried: the memory of the KR260 (which is a device and not a file), and many days without a break.
