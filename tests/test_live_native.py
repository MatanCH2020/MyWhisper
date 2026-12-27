"""Real hidden Windows EDIT, with focus isolated from the user's desktop."""
import ctypes
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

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

    def test_sibling_accessible_name_changes_keep_live_text_without_masking_navigation(self):
        from win_live import WinField
        from delivery import DestinationGuard
        native = WinField(self.create())
        native._call(0xB1, 5, 5)
        guard = DestinationGuard()
        guard.window, guard._identity = 123, (88, 124)
        guard._user = Mock()
        guard._user.IsChild.return_value = True
        guard.unchanged = lambda: not guard.changed.is_set()
        guard.verified_accessible_edit = True
        draft = Draft(native, guard)
        final = "בדיקת משפט שלם עם Python עד המילה האחרונה"
        for text in ("בדיקת", "בדיקת משפט", final):
            draft.update(text)
            self.assertEqual(native.snapshot().text, "קיים " + text)
            guard._observe(1, 0x800C, 125, -4, -1200, 88, 0)
        self.assertEqual(draft.updates, 3)
        guard._observe(1, 0x8005, 125, -4, -1200, 88, 0)
        draft.update(final + " אחר")
        self.assertTrue(draft.detached)
        self.assertEqual(native.snapshot().text, "קיים " + final)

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

    def test_prosemirror_reads_the_logical_leaf_for_a_mixed_rtl_draft(self):
        from live_field import Snapshot
        from uia_live import AccessibleField
        logical = "\u2066A\u2069 בדיקה"
        visual = "\u2069 בדיקהA\u2066"
        field = AccessibleField.__new__(AccessibleField)
        field.chrome = field.whole_draft = True
        field._check = Mock()
        field._static_text = Mock()
        field.element = Mock()
        leaf = SimpleNamespace(CurrentName=logical)
        leaves = field.element.FindAll.return_value
        leaves.Length = 1
        leaves.GetElement.return_value = leaf
        field.text = Mock()
        field.value = SimpleNamespace(CurrentValue=visual)
        doc = field.text.DocumentRange
        doc.GetText.return_value = doc.Clone.return_value.GetText.return_value = visual
        ranges = field.text.GetSelection.return_value
        ranges.Length = 1
        ranges.GetElement.return_value.GetText.return_value = ""
        self.assertEqual(field.snapshot(), Snapshot(logical, 9, 9))
        leaf.CurrentName = "B בדיקה"
        with self.assertRaises(ValueError):
            field.snapshot()
        leaves.Length = 2
        self.assertEqual(field.snapshot().text, visual)

    def test_rtl_range_endpoints_for_a_preexisting_prefix(self):
        from uia_live import AccessibleField
        logical = "קיים \u2066A\u2069 בדיקה"
        visual = "\u2069 בדיקהAקיים \u2066"
        endpoint = AccessibleField._endpoint
        self.assertEqual(endpoint(visual, logical, 5), 13)
        self.assertEqual(endpoint(visual, logical, len(logical)), 7)
        with self.assertRaises(ValueError):
            endpoint("אאA", "Aאא", 0)
        with self.assertRaises(ValueError):
            endpoint("אאA", "אAא", 1)

    def test_value_replacement_only_for_a_fully_owned_reordered_draft(self):
        from live_field import Snapshot, TargetChanged
        from uia_live import AccessibleField
        logical, visual = "A בדיקה", " בדיקהA"
        field = AccessibleField.__new__(AccessibleField)
        field.whole_draft = True
        field.text = Mock()
        field.text.DocumentRange.GetText.return_value = visual
        field._logical_value = Mock(return_value=logical)
        field.element = field._static_text = Mock()
        leaves = field.element.FindAll.return_value
        leaves.Length = 1
        leaves.GetElement.return_value.CurrentName = logical
        field.value = Mock()
        old = Snapshot(logical, 7, 7)
        field.snapshot = Mock(side_effect=[old, Snapshot("ידני", 4, 4)])
        with patch("uia_live.check_modifiers"), patch("uia_live.type_range") as send:
            with self.assertRaises(TargetChanged):
                field.replace(old, 0, 7, "בדיקה")
            field.value.SetValue.assert_not_called()
            send.assert_not_called()
            field.snapshot = Mock(side_effect=[old, old, Snapshot("בדיקה", 5, 5),
                                               Snapshot("בדיקה", 5, 5)])
            field.replace(old, 0, 7, "בדיקה")
            field.value.SetValue.assert_called_once_with("בדיקה")
            field.snapshot = Mock(return_value=old)
            field._selection = Mock(side_effect=ValueError)
            with self.assertRaises(ValueError):
                field.replace(old, 2, 7, "אחר")
            field.value.SetValue.assert_called_once()
            send.assert_not_called()

    def test_prosemirror_first_word_revision_uses_one_verified_write(self):
        from live_field import Snapshot
        from uia_live import AccessibleField
        field = AccessibleField.__new__(AccessibleField)
        field.whole_draft = True
        field.element = field._static_text = Mock()
        leaves = field.element.FindAll.return_value
        leaves.Length = 1
        leaves.GetElement.return_value.CurrentName = "מחר"
        field.text = Mock()
        field.text.DocumentRange.GetText.return_value = "מחר"
        field.value = Mock()
        before = Snapshot("מחר", 3, 3)
        after = Snapshot("מחרתיים בבוקר", 13, 13)
        field.snapshot = Mock(side_effect=[before, before, after, after])
        with patch("uia_live.check_modifiers"), patch("uia_live.type_range") as send:
            field.replace(before, 0, 3, after.text)
            field.value.SetValue.assert_called_once_with(after.text)
            send.assert_not_called()
            leaves.Length = 2
            field.snapshot = Mock(return_value=before)
            field._selection = Mock(side_effect=ValueError)
            with self.assertRaises(ValueError):
                field.replace(before, 0, 3, after.text)
            field.value.SetValue.assert_called_once()

    def test_modifier_after_preflight_does_not_lose_unsent_tail(self):
        from live_field import InputBusy, Snapshot
        from uia_live import AccessibleField
        field = AccessibleField.__new__(AccessibleField)
        field.window = 42
        old = Snapshot("מחר", 3, 3)
        field.snapshot = Mock(return_value=old)
        with patch("uia_live.user.GetForegroundWindow", return_value=42), \
                patch("uia_live.user.GetAsyncKeyState", side_effect=[0]*7 + [0x8000]), \
                patch("uia_live.user.SendInput") as send:
            with self.assertRaises(InputBusy):
                field.replace(old, 3, 3, " בבוקר")
            send.assert_not_called()

    def test_password_control_rejected_before_read(self):
        from win_live import WinField
        with self.assertRaises(ValueError):
            WinField(self.create(0x20))
