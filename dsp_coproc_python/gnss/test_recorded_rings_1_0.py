# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Recordings of record_samples go to the receiver, with what is missing in them"""
import contextlib
import datetime
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

import numpy as np

from dsp_coproc_python.c_library_1_0 import SOFTWARE
from dsp_coproc_python.gnss import drive_receiver_1_0 as program
from dsp_coproc_python.gnss.front_end_1_0 import BANDS
from dsp_coproc_python.gnss.knowledge_1_0 import Knowledge
from dsp_coproc_python.gnss.live_tracking_1_0 import Band, LiveTracker
from dsp_coproc_python.gnss.orbits_1_0 import LEAP_SECONDS
from dsp_coproc_python.gnss.packets_1_0 import LEVEL
from dsp_coproc_python.gnss.position_1_0 import from_geodetic
from dsp_coproc_python.gnss.recorded_rings_1_0 import RecordedRings
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.search_1_0 import Search
from dsp_coproc_python.gnss.signal_generator_1_0 import Sky
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, BEIDOU_B1I, GALILEO_E1, GLONASS_L1OF, GPS_L1CA, L1
from dsp_coproc_python.gnss.test_drive_1_0 import POSITION
from dsp_coproc_python.gnss.test_signal_generator_1_0 import START, constellation
from dsp_coproc_python.gnss.track_file_1_0 import read_log
from dsp_coproc_python.sample_ring_1_0 import SampleRing


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "recording"

    def write(self, *files, **others) -> None:
        """files: (name, format, rate, center, begin, samples, bytes)"""
        self.folder.mkdir(exist_ok=True)
        entries = []
        for name, form, rate, center, begin, count, content in files:
            (self.folder / name).write_bytes(content)
            entries.append({"name": name, "format": form, "rate": rate, "center": center, "bits": 8, "begin": begin, "samples": count,
                            "lost_by_radio": [[10, 20], [100, 5]], "unlisted_gaps_of_radio": 0, "lost_by_recorder": []})
        content = {"program": "record_samples", "version": 1, "state": "complete", "reason": "the time is over", "seconds": 1.5,
                   "utc": "2027-01-20T12:00:00.250Z", "files": entries}
        (self.folder / "recording.json").write_text(json.dumps(content | others))


class Read(Folder):
    def test_bands(self):
        """Each signal gets the file of its band. What is in a file behind the samples that it should have does not count"""
        data = np.random.default_rng(1).integers(-128, 128, 2 * 9000).astype(np.int8)
        rates = [61.44e6 / band.decimation for band in BANDS]
        self.write(*((f"samples-{n}.sc8", "sc8", rate, band.center + 1.5, 7.25, 8000, data.tobytes()) for n, (band, rate) in enumerate(zip(BANDS, rates))))
        recorded = RecordedRings(self.folder)
        self.assertEqual(recorded.start, datetime.datetime(2027, 1, 20, 12, 0, 0, 250000, datetime.timezone.utc))
        sources = recorded.sources()
        self.assertEqual(set(sources), {GPS_L1CA, GALILEO_E1, BEIDOU_B1C, BEIDOU_B1I, GLONASS_L1OF})
        self.assertIs(sources[GPS_L1CA], sources[GALILEO_E1])  # the receiver takes signals with the same source together
        for band, rate in zip(BANDS, rates):
            source = sources[band.signals[0]]
            self.assertEqual((source.rate, source.center, source.begin, len(source)), (rate, band.center + 1.5, 7.25, 8000))
            np.testing.assert_array_equal(source.read(0, 9000), data[:16000].astype(np.float32).view(np.complex64))
        self.assertEqual(len(RecordedRings(self.folder / "recording.json").sources(0.0005)[GPS_L1CA]), 7680)
        self.assertEqual(str(recorded), "1.5 s from 2027-01-20 12:00:00 UTC on, by the clock of that computer; lost by the radio 0.0000 s in 2 gaps, "
                                        "by the recorder 0.0000 s in 0 gaps")

    def test_wide_stream(self):
        """All bands come out of one file"""
        rate, count = 56e6, 56 * 4000
        wave = 100 * np.exp(2j * np.pi * (BANDS[1].center + 1e5 - 1582.5e6) / rate * np.arange(count))
        self.write(("samples-0.sc16", "sc16", rate, 1582.5e6, 0.5, count, np.stack([wave.real, wave.imag], 1).round().astype("<i2").tobytes()))
        sources = RecordedRings(self.folder).sources()
        self.assertEqual([(sources[signal].rate, sources[signal].center, sources[signal].begin) for signal in (GPS_L1CA, BEIDOU_B1I, GLONASS_L1OF)],
                         [(14e6, BANDS[0].center, 0.5), (5.6e6, BANDS[1].center, 0.5), (11.2e6, BANDS[2].center, 0.5)])
        got = sources[BEIDOU_B1I].read(5000, 5000)
        self.assertAlmostEqual(np.angle(np.mean(got[1:] * got[:-1].conj())) / (2 * np.pi) * 5.6e6, 1e5, delta=100)
        self.assertAlmostEqual(np.abs(got).mean(), 100, delta=2)

    def test_refused(self):
        self.write(("samples-0.sc8", "sc8", 15.36e6, L1, 0.0, 8001, bytes(16000)))
        with self.assertRaisesRegex(ValueError, "samples-0.sc8 is shorter than recording.json says"):
            RecordedRings(self.folder).sources()
        self.write(("samples-0.sc8", "sc8", 15.36e6, 2.44e9, 0.0, 8000, bytes(16000)))
        with self.assertRaisesRegex(ValueError, "no bands"):
            RecordedRings(self.folder).sources()
        self.write(version=2)
        with self.assertRaisesRegex(ValueError, "another version"):
            RecordedRings(self.folder)

    def test_not_complete(self):
        for state, reason, text in (("running", "", "it goes on, or the computer was switched off"), ("stopped", "no new samples", "stopped early: no new samples")):
            self.write(("samples-0.sc8", "sc8", 15.36e6, L1, 0.0, 8000, bytes(16000)), state=state, reason=reason)
            self.assertIn(text, str(RecordedRings(self.folder)))

    def test_gaps_that_are_in_no_list(self):
        """There were too many at once. So more is missing than the lists say"""
        self.write(("samples-0.sc8", "sc8", 15.36e6, L1, 0.0, 8000, bytes(16000)), ("samples-1.sc8", "sc8", 5.12e6, BANDS[1].center, 0.0, 8000, bytes(16000)))
        description = self.folder / "recording.json"
        content = json.loads(description.read_text())
        content["files"][1]["unlisted_gaps_of_radio"] = 7
        description.write_text(json.dumps(content))
        self.assertRegex(str(RecordedRings(self.folder)), "in 0 gaps, and 7 more gaps of the radio whose places nobody knows$")

    def test_level_without_the_missing_samples(self):
        """Zeros at the beginning do not make the others too strong for 16 bits"""
        values = np.full(100000, 30 + 40j, np.complex64)
        for missing, expected in ((0, LEVEL / 50), (9000, LEVEL / 50), (25000, LEVEL / 50), (100000, 1.0)):
            values[:missing] = 0
            self.assertAlmostEqual(LiveTracker._level(Band(Samples(values, 1e5), 0.005)), expected, places=4)  # pylint: disable=protected-access

    def test_search_in_a_gap(self):
        """No satellite in zeros, and no warning about them"""
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            self.assertIsNone(Search(Samples(np.zeros(2048 * 30), 2.048e6), GPS_L1CA, 0.02).find(1))


class WholeWay(Folder):
    def test_from_the_rings_to_a_position(self):
        """Simulated signals in three rings, as of a radio with 8 bits that loses some. record_samples writes the files, and the program for a drive
        reads them. The positions go on over a gap"""
        build, shared = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(build.cleanup)
        self.addCleanup(shared.cleanup)
        subprocess.run(["make", "-s", "-C", str(SOFTWARE / "sample_ring"), f"BUILD={build.name}"], check=True)
        orbits, seconds, missing, noise = constellation(), 6.2, (150, 550), np.random.default_rng(1)
        begin = START + datetime.timedelta(seconds=4)  # the time in the data of GPS begins at 3.0 s
        skies = [Sky(orbits, begin, POSITION, seconds, rate, band.center, (band.signals[0],), oscillator=1e-6)
                 for rate, band in zip((2.048e6, 4.096e6, 6.144e6), BANDS)]
        rings = [SampleRing.create(f"{shared.name}/ring-{n}", f"{shared.name}/memory", sky.rate, sky.center, 1 << 13, 8, 1 << 24, False, offset=n << 24)
                 for n, sky in enumerate(skies)]
        for ring in rings:
            self.addCleanup(ring.close)
        recorder = subprocess.Popen([f"{build.name}/record_samples", "--memory", f"{shared.name}/memory", "--buffer", "8", str(self.folder),
                                     *(f"{shared.name}/ring-{n}" for n in range(3))], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(recorder.communicate)
        self.addCleanup(recorder.kill)
        while not (self.folder / "recording.json").exists():
            for ring in rings:  # it begins when samples come. So some of this noise is in the recording too
                ring.write(noise.integers(-8, 8, 2 * round(ring.rate / 1000)).astype(np.int16) * 256)
            time.sleep(0.001)
            self.assertIsNone(recorder.poll())
        early = rings[0].written / rings[0].rate
        for n in range(round(seconds * 100)):
            for ring, sky in zip(rings, skies):
                count = round(sky.rate / 100)
                if any(first <= n < first + 10 for first in missing):
                    ring.lost(count)
                else:
                    ring.write(np.rint(sky.read(n * count, count).view(np.float32) * 4 / np.sqrt(sky.rate / 2)).astype(np.int16) * 256)
        for ring in rings:
            ring.end()
        output, problems = recorder.communicate(timeout=300)
        self.assertEqual((recorder.returncode, problems), (0, ""), output)

        description = self.folder / "recording.json"
        content = json.loads(description.read_text())
        for entry in content["files"]:
            self.assertEqual(entry["lost_by_recorder"], [])
            self.assertEqual(len(entry["lost_by_radio"]), len(missing))
            for (first, count), expected in zip(entry["lost_by_radio"], missing):
                self.assertAlmostEqual(entry["begin"] + first / entry["rate"], early + expected / 100, places=9)
                self.assertEqual(count, round(0.1 * entry["rate"]))
        # As if the computer had been there at that time. Its clock is wrong by a minute
        begun = begin - datetime.timedelta(seconds=LEAP_SECONDS + early - content["files"][0]["begin"])
        content["utc"] = (begun + datetime.timedelta(seconds=60)).isoformat(timespec="milliseconds") + "Z"
        description.write_text(json.dumps(content))
        log = self.folder.with_name("drive.csv")
        Knowledge(orbits).save(log.with_name("receiver_state.json"))
        arguments = ["drive_receiver", str(log), "--recording", "record_samples", str(self.folder), "--signals", "gps,b1i", "--most", "10"]
        screen = io.StringIO()
        with mock.patch.object(program, "on_signal"), mock.patch.object(sys, "argv", arguments), contextlib.redirect_stdout(screen):
            self.assertEqual(program.main(), 0)
        self.assertIn("lost by the radio 0.2000 s in 2 gaps, by the recorder 0.0000 s in 0 gaps\n", screen.getvalue())
        points = read_log(log)
        self.assertGreater(len(points), 4)
        for point in points:
            found = from_geodetic(np.radians(point.latitude), np.radians(point.longitude), point.height)
            self.assertLess(np.linalg.norm(found - POSITION), 25)
            after = (point.time.replace(tzinfo=None) - begun).total_seconds()
            self.assertTrue(3 < after < early + seconds, after)
        self.assertGreater(points[-1].satellites, 7)  # those of BeiDou are there too


if __name__ == "__main__":
    unittest.main()
