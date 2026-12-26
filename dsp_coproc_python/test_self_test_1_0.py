# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Tests of what the self test says when a check fails. That it finds nothing wrong is tested in the simulation of the KR260."""
import unittest
from types import SimpleNamespace
from unittest import mock

from dsp_coproc_python import self_test_1_0 as self_test
from dsp_coproc_python.sgdma_1_0 import ChannelError, DropReason


class Channel(SimpleNamespace):
    """Where it is, as in the registers: stop() clears it"""

    def start(self) -> None:
        self.head, self.next, self.error = 3, 4, ChannelError.BUS_READ

    def stop(self) -> None:
        self.head, self.next, self.error = 0, 0, ChannelError.NONE


class SelfTestTest(unittest.TestCase):
    def setUp(self):
        self.reports = []
        self.sending, self.receiving = Channel(dropped=0xFFFF, drop_reason=DropReason.UNKNOWN_BLOCK), Channel()
        with mock.patch.object(self_test, "Sgdma") as dma, mock.patch.object(self_test.FpgaVersion, "read"):
            dma.return_value.from_software.return_value = self.sending
            dma.return_value.to_software.return_value = self.receiving
            self.test = self_test.SelfTest(mock.Mock(**{"now.return_value": 0.0}), report=self.reports.append)
        self.reports.clear()

    def fail_with(self, error, while_it_runs=lambda: None):
        """The first check ends with this error, and so does the test"""
        def interrupt():
            while_it_runs()
            raise error
        with mock.patch.object(self.test, "interrupt", interrupt), self.assertRaises(type(error)) as caught:
            self.test.run()
        self.assertIs(caught.exception, error)

    def test_state_after_an_error(self):
        """It comes after the error, and is from before stop(). What was dropped earlier does not count."""
        self.fail_with(TimeoutError("nothing has come"))
        self.assertEqual(self.reports, [
            "interrupt: TimeoutError, nothing has come",
            "from software: head 3, tail 4, error BUS_READ, 0 packets dropped. To software: head 3, next 4, error BUS_READ"])
        self.assertEqual((self.sending.head, self.receiving.head), (0, 0))

    def test_dropped_packets(self):
        def drop():
            self.sending.dropped, self.sending.drop_reason = 1, DropReason.BAD_HEADER  # 16 bits have come to their end
        self.fail_with(TimeoutError(), drop)
        self.assertIn(", 2 packets dropped, the last one because of BAD_HEADER. ", self.reports[-1])

    def test_channel_does_not_stop(self):
        """That does not hide the first error, and the other channel is stopped all the same"""
        def hang():
            self.sending.stop = mock.Mock(side_effect=TimeoutError("the channel does not stop"))
        self.fail_with(self_test.SelfTestError("wrong"), hang)
        self.sending.stop.assert_called_once()
        self.assertEqual(self.receiving.head, 0)


if __name__ == "__main__":
    unittest.main()
