"""Real hidden Windows EDIT, with focus isolated from the user's desktop."""
import ctypes
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from live_field import Draft


@unittest.skipUnless(sys.platform == "win32", "Win32 native control")
class WinEditTest(unittest.TestCase):
    def setUp(self):
        from ctypes import wintypes as w
        from win_live import user
        user.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                                         ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                         w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
        user.CreateWindowExW.restype = w.HWND
        user.DestroyWindow.argtypes = [w.HWND]
        self.user = user

    def create(self, style=0):
        handle = self.user.CreateWindowExW(0, "EDIT", "קיים ", 0x80800000 | style,
                                             0, 0, 400, 40, None, None, None, None)
        self.assertTrue(handle)
        self.addCleanup(self.user.DestroyWindow, handle)
        self.enterContext(patch("win_live.focus", return_value=SimpleNamespace(focus=handle)))
        return handle

    def test_real_utf16_selection_and_undo(self):
        from win_live import WinField
        editor = WinField(self.create())
        editor._call(0xB1, 5, 5)
        guard = SimpleNamespace(unchanged=lambda: True)
        draft = Draft(editor, guard)
        draft.update("שלום 👋")
        draft.update("שלום 👋 GitHub")
        draft.update("שלום 👋 Python")
        self.assertEqual(editor.snapshot().text, "קיים שלום 👋 Python")
        draft.cancel()
        self.assertEqual(editor.snapshot().text, "קיים ")

    def test_uia_held_ctrl_is_not_an_unacknowledged_write(self):
        from live_field import InputBusy, Snapshot
        from uia_live import AccessibleField
        field = AccessibleField.__new__(AccessibleField)
        with patch("uia_live.check_modifiers", side_effect=ValueError), \
                patch("uia_live.type_range") as send:
            with self.assertRaises(InputBusy):
                field.replace(Snapshot("", 0, 0), 0, 0, "בדיקה")
            send.assert_not_called()

    def test_password_control_rejected_before_read(self):
        from win_live import WinField
        with self.assertRaises(ValueError):
            WinField(self.create(0x20))
