"""Exercise CloseClipboard on a disposable GitHub Windows runner. No key injection."""
import os
from pathlib import Path
import sys
import unittest


@unittest.skipUnless(
    sys.platform == "win32" and os.getenv("GITHUB_ACTIONS") == "true"
    and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted",
    "Only use the private clipboard of a disposable hosted Windows runner",
)
class NativeClipboardTest(unittest.TestCase):
    def test_write_survives_close_and_restore_respects_external_copy(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
        self.addCleanup(sys.path.pop, 0)
        from winclipboard import WindowsClipboard, current_sequence

        seen = []
        with WindowsClipboard(on_write=seen.append) as clipboard, WindowsClipboard() as other:
            other.write_text("first", preserve=False)
            previous, sequence = clipboard.write_text("תמלול Windows 123")
            print(f"Windows clipboard: recorded={seen}, returned={sequence}, closed={current_sequence()}")
            self.assertTrue(clipboard.matches_sequence(sequence))
            self.assertIn(sequence, seen)
            self.assertTrue(clipboard.restore(previous, sequence))
            self.assertIn(current_sequence(), seen)
            previous, sequence = clipboard.write_text("second")
            other.write_text("third", preserve=False)
            self.assertFalse(clipboard.matches_sequence(sequence))
            self.assertFalse(clipboard.restore(previous, sequence))
            self.assertNotIn(current_sequence(), seen)
