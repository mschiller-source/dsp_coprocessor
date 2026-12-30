# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""vivado/fpga_version.tcl writes what fpga_version_1_0 reads, for git repositories of all kinds. It needs git and no Vivado."""
import os
import subprocess
import tempfile
import tkinter
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote

from dsp_coproc_python.fpga_version_1_0 import WINDOW, FpgaVersion

SCRIPT = Path(__file__).resolve().parent.parent / "vivado" / "fpga_version.tcl"
GITLAB = dict(GITLAB_CI="true", CI_JOB_ID="1234", CI_DEFAULT_BRANCH="main")
# Nothing of the person or the CI job that runs this
ENVIRONMENT = {name: value for name, value in os.environ.items() if not name.startswith(("CI_", "GITLAB_", "GIT_"))}
ENVIRONMENT |= dict(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
for role in ("AUTHOR", "COMMITTER"):
    ENVIRONMENT |= {f"GIT_{role}_NAME": "Nobody", f"GIT_{role}_EMAIL": "nobody@example.com"}


class FpgaVersionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "version.mem"
        self.repository = Path(folder.name) / "repository"
        self.repository.mkdir(parents=True)
        self.environment(**{})

    def environment(self, **variables):
        patch = mock.patch.dict(os.environ, ENVIRONMENT | variables, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *arguments) -> str:
        return subprocess.run(["git", *arguments], cwd=self.repository, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, text="1") -> str:
        """A repository with one more commit. Returns its name."""
        self.git("init", "-q", "-b", "main")
        (self.repository / "file").write_text(text)
        self.git("add", "file")
        self.git("commit", "-q", "-m", text)
        return self.git("rev-parse", "HEAD")

    def write(self, *notes) -> FpgaVersion:
        """What software reads after the script has run in a folder of the repository"""
        tcl = tkinter.Tcl()
        tcl.call("source", str(SCRIPT))
        start = datetime.now(timezone.utc).replace(microsecond=0)
        text = tcl.call("write_fpga_version", str(self.file), str(self.repository), notes)
        version = FpgaVersion.from_file(self.file)
        self.assertTrue(version.known)
        self.assertTrue(start <= version.made <= start + timedelta(seconds=20), version.made)
        self.assertTrue(text.startswith(version.text))
        self.assertIn(f"made {version.made:%Y-%m-%d %H:%M:%S} UTC", version.text)
        # The same from the FPGA
        words = [int(line, 16) for line in self.file.read_text().splitlines()]
        hardware = SimpleNamespace(read_register=lambda address: words[(address - WINDOW) // 4])
        self.assertEqual(FpgaVersion.read(hardware), version)
        return version

    def test_commit(self):
        commit = self.commit()
        version = self.write("Vivado 1.2", "a note")
        self.assertEqual((version.commit, version.changed, version.release), (commit[:8], False, (0, 0, 0)))
        self.assertEqual(version.text, f"{commit[:8]}\ncommit {commit}\nmade {version.made:%Y-%m-%d %H:%M:%S} UTC by hand\nVivado 1.2\na note")
        self.assertEqual(str(version), f"{commit[:8]}, made {version.made:%Y-%m-%d %H:%M} UTC")

    def test_changes(self):
        """A file that is not as in the commit, and one that git does not know, as it could be a source too. Not one that git ignores."""
        commit = self.commit()
        for name, text, changed in (("file", "2", True), ("file", "1", False), ("new", "", True), (".gitignore", "", True)):
            with self.subTest(name=name, text=text):
                (self.repository / name).write_text(text)
                version = self.write()
                self.assertEqual((version.commit, version.changed), (commit[:8], changed))
                self.assertEqual(version.text.splitlines()[:2], [commit[:8] + "-dirty" * changed, f"commit {commit}" + ", with changes" * changed])
                if name != "file":
                    (self.repository / name).unlink()
        self.git("config", "status.showUntrackedFiles", "no")  # as some people have it
        (self.repository / "new").write_text("")
        self.assertTrue(self.write().changed)
        (self.repository / "new").unlink()
        (self.repository / ".git" / "info" / "exclude").write_text("build\n")
        (self.repository / "build").write_text("")
        self.assertFalse(self.write().changed)

    def test_release(self):
        """The last tag with a name such as v1.2.3"""
        self.commit()
        self.git("tag", "v0.0.1")
        for tag, release in (("v1.20.255", (1, 20, 255)), ("v08.09.010", (8, 9, 10)), ("v2.0.0", (2, 0, 0))):
            commit = self.commit(tag)
            self.git("tag", "-a", tag, "-m", "a release")
            self.git("tag", "other")
            version = self.write()
            self.assertEqual((version.release, version.text.splitlines()[0]), (release, tag))
            self.git("tag", "-d", "other")
        commit = self.commit("one more")
        version = self.write()
        self.assertEqual((version.release, version.text.splitlines()[0]), ((2, 0, 0), f"v2.0.0-1-g{commit[:8]}"))
        for tag in ("v3.0", "v3", "v2.1.0-rc1", "v2.1.0.4"):  # no such names
            self.git("tag", tag)
            self.assertEqual(self.write().release, (2, 0, 0))
            self.git("tag", "-d", tag)
        self.commit("too large")
        self.git("tag", "v1.256.0")
        self.assertRaisesRegex(tkinter.TclError, "below 256", self.write)

    def test_gitlab(self):
        """Who made it. A tag has no branch there, and git no name for the branch."""
        self.commit()
        self.git("checkout", "-q", "--detach")
        automatic, release, branch, main = (1 << number for number in range(24, 28))
        for variables, flags in ((dict(CI_COMMIT_BRANCH="main"), automatic | main), (dict(CI_COMMIT_BRANCH="new"), automatic | branch),
                                 (dict(CI_COMMIT_TAG="v1.2.3"), automatic | release)):
            with self.subTest(variables):
                self.environment(**GITLAB, **variables)
                version = self.write()
                self.assertEqual(version.time & 0xFF000000, flags)
                self.assertIn("UTC by GitLab, job 1234", version.text)
        self.environment(CI_COMMIT_BRANCH="main", CI_DEFAULT_BRANCH="main")
        self.assertEqual(self.write().time & 0xFF000000, 0)

    def test_several_tags(self):
        """In the pipeline of a tag it is that one, and not the newest one of the commit"""
        self.commit()
        for tag in ("v1.2.3", "v1.2.4", "v1.3.0-rc1"):
            self.git("tag", tag)
        for tag, release in (("v1.2.3", (1, 2, 3)), ("v1.2.4", (1, 2, 4)), ("v1.3.0-rc1", (1, 2, 3))):
            self.environment(**GITLAB, CI_COMMIT_TAG=tag)
            version = self.write()
            self.assertEqual((version.text.splitlines()[0], version.release), (tag, release))
        # One that was made with -a and renamed has the old name in it
        self.commit("2")
        self.git("tag", "-a", "v1.4.O", "-m", "a release")
        self.git("tag", "v1.4.0", "v1.4.O")
        self.git("tag", "-d", "v1.4.O")
        self.environment(**GITLAB, CI_COMMIT_TAG="v1.4.0")
        version = self.write()
        self.assertEqual((version.text.splitlines()[0], version.release), ("v1.4.0", (1, 4, 0)))

    def test_other_repository(self):
        """The files without their repository, in a folder of another one that does not know them, or that has them"""
        self.commit()
        self.git("tag", "v7.0.0")
        around, self.repository = self.repository, self.repository / "project"
        self.repository.mkdir()
        (self.repository / "source").write_text("")
        self.assertEqual((self.write().commit, self.write().release), ("", (0, 0, 0)))
        (around / ".gitignore").write_text("*")
        self.assertEqual(self.write().commit, "")
        self.git("add", "-f", "source")
        self.git("commit", "-q", "-m", "with the project")
        self.assertEqual(self.write().commit, self.git("rev-parse", "HEAD")[:8])

    def test_no_git(self):
        """The files without the repository. GitLab always has it, so there it is an error."""
        version = self.write()
        self.assertEqual((version.commit, version.release, version.changed), ("", (0, 0, 0), False))
        self.assertEqual(str(version), f"from an unknown commit, made {version.made:%Y-%m-%d %H:%M} UTC")
        self.environment(**GITLAB, CI_COMMIT_BRANCH="main")
        self.assertRaisesRegex(tkinter.TclError, "no commit", self.write)

    def test_other_owner(self):
        """Git does not work in the files of another user by itself. In a CI job they are."""
        commit = self.commit()
        self.environment(GIT_TEST_ASSUME_DIFFERENT_OWNER="1")
        self.assertRaises(subprocess.CalledProcessError, self.git, "status")
        version = self.write()
        self.assertEqual((version.commit, version.changed), (commit[:8], False))

    def test_commands_of_others(self):
        """The settings of a repository can name a command that git runs. Not if it is around the project and of another user."""
        self.commit()
        ran = self.file.parent / "ran"
        self.git("config", "core.fsmonitor", f"touch {ran}; false")
        self.git("status")
        self.assertTrue(ran.exists())
        ran.unlink()
        self.repository = self.repository / "project"
        self.repository.mkdir()
        self.environment(GIT_TEST_ASSUME_DIFFERENT_OWNER="1")
        self.assertEqual(self.write().commit, "")
        self.assertFalse(ran.exists())

    def test_broken(self):
        """If git cannot tell what has changed, nobody claims that nothing has"""
        self.commit()
        (self.repository / ".git" / "index").write_bytes(b"no index")
        self.assertRaisesRegex(tkinter.TclError, "git ls-files", self.write)

    def test_long_text(self):
        """What is too long is cut off. The last character is always 0."""
        self.commit()
        for length in (*range(850, 960), 5000):
            version = self.write("x" * length)
            self.assertLessEqual(len(version.text), 1023)
            self.assertEqual(version.text.count("x"), min(length, 1023 - len(version.text.rstrip("x"))))
        self.assertEqual(len(version.text), 1023)

    def test_not_filled(self):
        """A bitstream of somebody who does not use the script"""
        self.file.write_text("00000000\n" * 512)
        version = FpgaVersion.from_file(self.file)
        self.assertEqual((version.known, version.commit, version.text), (False, "", ""))
        self.assertEqual(str(version), "a bitstream that does not say what it is")
        self.file.write_text("00000000\n" * 511)
        self.assertRaisesRegex(ValueError, "511 words", FpgaVersion.from_file, self.file)

    def test_answer_of_a_radio(self):
        """The line on the socket of usrp_source has the same in it"""
        self.commit()
        version = self.write("100 % = all")
        registers = zip(("date", "time", "release", "options", "commit"),
                        (version.date, version.time, version.release_numbers, version.options, version.commit_digits), strict=True)
        line = "ok there=1 " + " ".join(f"{name}={value:08x}" for name, value in registers) + " text="
        self.assertEqual(FpgaVersion.from_answer(line + quote(version.text + "\n") + "\n"), version)
        self.assertEqual(FpgaVersion.from_answer(line + "a%00b").text, "a")
        self.assertFalse(FpgaVersion.from_answer(line.replace(f"date={version.date:08x}", "date=ffffffff") + "%FF%FF").known)
        for nothing in ("ok", "ok there=0", "ok there=1", "ok there=1 date=07ea0101"):
            self.assertIsNone(FpgaVersion.from_answer(nothing))
        for wrong in ("", "error this is neither state nor set", "ok text=x", line.replace("date=", "date=x"), line.replace("time=", "time=-"),
                      line.replace("commit=", "commit=1")):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                FpgaVersion.from_answer(wrong)


if __name__ == "__main__":
    unittest.main()
