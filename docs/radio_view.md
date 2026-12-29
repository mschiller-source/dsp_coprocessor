<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# The radio in a web browser

`radio_view_1_0` shows what a radio receives while [usrp_source](../software/usrp_source/README.md) takes its samples: spectrum and waterfall, the level of each
channel, lost samples, and what the GPS receiver on its board says. It can also tune the radio, and [record](#recordings) what it receives. A browser on any
computer or phone in the same network is enough.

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
| `--records "NAME=PATH,MB/s"` | [A place for recordings](#recordings). More than once if needed. Without it, there are none |
| `--recorder PATH` | The program `record_samples`: `build/software/record_samples` if not given |
| `--download-rate MB/s` | For [downloads while a recording runs](#downloads): 10 if not given. 0 lets them wait until it has ended |

**Without a radio** there is a demonstration, with samples, a control socket and satellites that are all made up:

```
python3 -m dsp_coproc_python.radio_view_demo_1_0 --listen 127.0.0.1:8080
```

`--lose 20` loses some samples every 20 s, `--fail 30` lets the radio fail after 30 s and come again after 5, and options of the view such as `--view-only` go
there. It has two places for recordings in `/var/tmp`, a slow and a fast one, and deletes them when it ends.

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
- **More than one page** can be open. Each has its own subchannel, bins and updates, but there is only one radio: if somebody tunes it, all see that.
- **At most 5 pages and downloads together in one browser,** side by side. It makes only 6 connections to one computer, and a list or another download needs one
  too. If none is left, `Apply`, `Stop` and `Delete` take 2 s longer: the page gives its own back for that. A page that nobody sees, in another tab or on a phone
  that is locked, does that after 5 s. So its waterfall has a gap then.

## Recordings

With `--records` the page has a panel `Record` beside the settings, and a second tab, `Recordings`, with all that was recorded. Without it there is neither. The
view starts and stops [record_samples](live_samples.md#recording) for that, which writes the samples into files.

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
- **While it runs,** a bar at the top shows its time and size, what was lost, and `Stop`, in both tabs and on every page that is open. If the place is too slow for
  the moment, the bar says by how many seconds the files are behind, and from how many on samples are lost. The recording goes on when all pages are closed. There
  is only one at a time.
- **Tuning ends it,** and so does another mode, because both make new rings. `Apply` asks first. Another gain does not end it.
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

**If downloads cost samples** on the computer with the radio, `--download-rate 0` is the answer. [Nobody has tried that yet](#what-has-been-tried) on a Raspberry
Pi.

### What a file is

One signed byte for I, one for Q, and so on, without a header. This is `sc8`. 16 bits, as `record_samples` can write them, are sent as `sc8` too: the upper 8 of
them.

**The name says all that it takes to use it:** `2026-12-29_122807Z_1575.420MHz_15.36MSPS.sc8` begins on 2026-12-29 at 12:28:07 UTC, its center is at 1575.42
MHz, and it has 15.36 million samples a second. The time is that of the first sample, by the clock of the computer with the radio, without the part of a second. All
files of a recording begin at the same instant.

**The time is only as right as that clock.** A Raspberry Pi has none that goes on without power, so away from a network, as in a car, it can be wrong by any amount.
The list says so if no time server had set it, and [`utc_remark`](live_samples.md#what-is-in-the-folder) how exact it was if one had.

```
import numpy as np
raw = np.fromfile("2026-12-29_122807Z_1575.420MHz_15.36MSPS.sc8", np.int8, count=2 * 15_360_000)     # the first second
samples = raw.astype(np.float32).view(np.complex64) / 128
```

`offset=` goes to a later part, in bytes: 2 for each sample. A whole file at once needs 9 times its size in memory, which is 17 GB for a minute of subchannel 0.

`2026-12-29_122807Z_recording.json` has the exact time and [where samples are missing](live_samples.md#what-is-in-the-folder). There they are zeros in the
files. The names in it are those of the downloads. So with all files in one folder, and this one renamed to `recording.json`, the receiver takes them [as a
recording](live_samples.md#using-it).

## Who can use it

**There is no password, and nothing is encrypted.** Everybody in the same network who opens the page

| | |
| --- | --- |
| sees | the spectrum and the settings, and with `--gps` where the antenna is, to some metres, and the satellites |
| gets, with `--records` | all recordings in these places. **Those of navigation satellites show where the antenna was,** also without `--gps` |
| can change, but not with `--view-only` | the frequencies, the mode and the gain. That interrupts the samples for all programs that use them |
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
- **Recordings and downloads** come on top of `--share`: their time does not count for the spectra. On the PC, a download without a limit takes 18 % of a core
  with 400 MB a second. With 110 MB a second, as over a network of 1 Gbit/s, it is 3 %, or 15 % for a file with 16 bits, which has to be converted. A file is never
  in memory as a whole.
- **If the computer has nothing left for downloads, they can hold up the page.** They come last, and Python lets only one thread at a time go on, also if that one
  has to wait for the processor. This was measured on the PC with the whole view on one core, beside a program that never rests, and three downloads with 110 MB a
  second together. With files of 8 bits, 70 and 69 of 70 spectra came in two runs, but only 10 in a third one, when the PC had more to do (24 without a download). With
  16 bits only 4 to 6 came, with up to 3 s between them, and an answer took up to 1.4 s. The page only makes files with 8 bits. While a recording runs all downloads
  are slow: then 102 to 116 of 120 came, also with 16 bits. Samples are not lost by that, as they are recorded by another program.

## What a browser gets

For other programs that want the same. Errors are JSON with `error`, a text for a human.

`GET /` is the page, with `/radio_view_1_0.css` and `.js`, and `/recordings_1_0.css` and `.js`.

`GET /events?channel=0&bins=1024&rate=1` are [server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html): channel 0 to 2 (all the same
for the wide stream), 256, 512, 1024, 2048 or 4096 bins, and 1, 2, 5 or 10 spectra a second. `spectra=0` leaves them out, and all other events still come. Anything
else is a 400. Up to 8 pages at a time, then a 503. One that reads too slowly misses events, and one that takes nothing for 10 s is thrown out. So is one that needs
more than 10 s to send its request.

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

All of `mode`, `center`, `bands` and `gain` can be left out or `null`. It answers `{"ok": true}` when the new samples come. 400 says that a value is not
possible, 403 that nobody may change something, or that another web site asks, and 409 that the radio has refused it, does not answer, or is busy with another
change.

**Recordings,** only with `--records`. The errors are the same, with 404 for what is not there, and 503 for a place that does not answer, too many downloads, or none
because of a recording:

| | |
| --- | --- |
| `POST /record` | `{"place": "NAS", "channels": [0, 1, 2], "seconds": 60}` begins one, and answers with its `folder` when samples come into the files. `seconds` can be `null`. `{"stop": true}` ends it. If it hangs, a second one after 10 s kills it |
| `GET /recordings` | `recordings`, the newest first, and `away`, the places that are not there. Each recording has `utc`, `clock_set` (`false` if no time server had set it), `seconds`, `state` (also `running`, or `interrupted` after a loss of power), `reason`, `problem`, what is lost, and `files` with `channel`, `center`, `rate`, `bytes`, `name` and `url` |
| `GET /recordings/PLACE/FOLDER/FILE` | A file, at the `url` from the list. With `Range` for a part of it. `HEAD` answers the same without the file. The text of an error is in the header `Problem` then, with `%20` and so on |
| `DELETE /recordings/PLACE/FOLDER` | Deletes a recording. `kept` says if other files are in the folder |

```
curl -H 'Content-Type: application/json' -d '{"place": "NAS", "channels": [0], "seconds": 10}' http://192.0.2.1:8080/record
curl http://192.0.2.1:8080/recordings
curl -OJ http://192.0.2.1:8080/recordings/NAS/2026-12-29_122807Z/samples-0.sc8
```

## What has been tried

`python -m unittest dsp_coproc_python.test_radio_view_1_0` takes about a minute. It checks

- the place and the level of carriers, up to both edges and with all numbers of bins, noise with a known level, a burst that only the peak shows, and lost
  samples
- programs with a radio that end, fail, are killed and come again, and that change the mode, or have another memory
- pages that never read, too many of them, wrong requests, other names and other web sites
- settings that are right, wrong, refused, or not answered, with the radio of the demonstration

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

With the demonstration on a PC, all three subchannels with the full rate went onto a disk for 10 s each time, and no sample was lost, neither without downloads nor
with one or three of them from the same disk. The files were at most 0.3 s behind in all three cases. With downloads that were not limited, but still had the lowest
priority, they were up to 0.7 s behind.

`python -m unittest software/usrp_source/test_view_1_0.py` runs it with the real `usrp_source`, and a stand-in for UHD that receives a carrier. Whatever is tuned, in
both modes, the carrier has to be at its own frequency in the spectrum. It also takes a frequency that is not possible, a radio that refuses one, another gain, the
satellites, and programs that are killed and started again.

The page has no test of its own here. By hand, it has been through all of that in Chrome, with the real programs, on a large screen and as on a phone, with two pages at
the same time and with seven tabs, and with `send_samples` and `receive_samples` beside it. Also recording, with the same stand-in for UHD: each file that Chrome has
saved had the samples of the disk, and the carrier was where the center and the rate in its name say. Not in Firefox or Safari, and not on a real phone.

With a real radio on a Raspberry Pi 4, for a few minutes each:

| | Result |
| --- | --- |
| Another center, band or mode | The new samples are there after 0.12 to 0.21 s, and the page has them at once. Another gain takes 0.02 s |
| A real carrier at 880 MHz, in band 0 at two places, in band 1 and in the wide stream | Always shown at 880 MHz, to half a bin |
| The three bands | No sample lost, with a page open and with other settings all the time |
| The wide stream | 3 gaps of 33 to 89 ms in 3 minutes, with a page open. None in 25 s without one, which is too short to know if that makes a difference |
| The satellites | All that the GPS receiver on the board hears, of GPS, Galileo, BeiDou and GLONASS |

Not tried: the memory of the KR260 (which is a device and not a file), many days without a break, recordings that are started from the page with a real radio, an SD
card or a file server, and downloads beside a real radio, with or without a recording.
