"""Synthetic capture regressions; no native audio stream or device access."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import recorder


class CaptureInterruptionTest(unittest.TestCase):
    def setUp(self):
        self.stream = Mock()
        self.open_stream = patch.object(recorder.sd, "InputStream",
                                        return_value=self.stream).start()
        self.addCleanup(patch.stopall)
        patch.object(recorder, "capture_rate", return_value=16000).start()
        self.rec = recorder.Recorder()
        self.block = np.array([[0.125], [0.25]], dtype=np.float32)

    def begin(self):
        self.rec.start()
        return self.open_stream.call_args.kwargs["callback"]

    def push(self, callback, overflow=False):
        callback(self.block, len(self.block), None,
                 SimpleNamespace(input_overflow=True) if overflow else None)

    def test_driver_stopped_or_callbacks_stalled_preserve_take(self):
        for reason in ("stopped", "stalled"):
            callback = self.begin()
            self.push(callback)
            self.stream.active = reason != "stopped"
            if reason == "stalled":
                self.rec._last_block[0] -= 5
            self.assertTrue(self.rec.interrupted())
            np.testing.assert_array_equal(self.rec.stop(), self.block[:, 0])
            self.assertTrue(self.rec.last_capture_partial)

    def test_stop_and_close_errors_preserve_samples_and_attempt_close(self):
        for method in ("stop", "close"):
            with self.subTest(method=method):
                self.stream.reset_mock(side_effect=True)
                callback = self.begin()
                self.push(callback)
                getattr(self.stream, method).side_effect = RuntimeError("device lost")
                np.testing.assert_array_equal(self.rec.stop(), self.block[:, 0])
                self.assertTrue(self.rec.last_capture_partial)
                self.assertFalse(self.rec.recording)
                self.assertIsNone(self.rec._stream)
                self.stream.close.assert_called_once()

    def test_overflow_marks_take_but_not_next_and_old_callback_is_ignored(self):
        first = self.begin()
        self.push(first, overflow=True)
        np.testing.assert_array_equal(self.rec.stop(), self.block[:, 0])
        self.assertTrue(self.rec.last_capture_partial)
        second = self.begin()
        self.push(first, overflow=True)
        self.push(second)
        np.testing.assert_array_equal(self.rec.stop(), self.block[:, 0])
        self.assertFalse(self.rec.last_capture_partial)
