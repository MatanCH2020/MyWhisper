"""A failed native foreground monitor must never authorize automatic paste."""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import delivery


class DeliveryGuardTest(unittest.TestCase):
    def setUp(self):
        self.focus = self.enterContext(patch.object(delivery, "_focus", return_value=(88, 124)))

    def test_focus_loss_or_different_child_blocks(self):
        with patch.object(delivery, "foreground_window", return_value=123), \
             patch.object(delivery.ctypes, "WinDLL"):
            guard = delivery.DestinationGuard().start()
            self.addCleanup(guard.close)
            self.assertTrue(guard.unchanged())
            for current in (None, (88, 125), (89, 124)):
                self.focus.return_value = current
                self.assertFalse(guard.unchanged())

    def test_same_window_event_blocks_even_if_editor_is_reused(self):
        with patch.object(delivery, "foreground_window", return_value=123), \
             patch.object(delivery.ctypes, "WinDLL") as dll:
            dll.return_value.IsChild.return_value = 0
            for event in (0x8005, 0x8006, 0x800C, 0x800F, 0x0105):
                guard = delivery.DestinationGuard().start()
                self.assertTrue(guard.unchanged())
                guard._callback(1, 0x800C, 900, 0, 0, 88, 0)
                self.assertTrue(guard.unchanged())
                guard._callback(1, event, 123, 0, 0, 88, 0)
                self.assertFalse(guard.unchanged())
                guard.close()

    def test_live_editor_child_name_notifications_do_not_mask_focus_or_navigation(self):
        with patch.object(delivery, "foreground_window", return_value=123), patch.object(delivery.ctypes, "WinDLL"):
            for event in (0x8005, 0x0105, 0x800F):
                guard = delivery.DestinationGuard().start()
                guard.verified_accessible_edit = True
                guard._callback(1, 0x800C, 124, -4, -1200, 88, 0)
                self.assertTrue(guard.unchanged())
                guard._callback(1, event, 124, -4, -1200, 88, 0)
                self.assertFalse(guard.unchanged())
                self.assertEqual(guard.blocked_by, f"event_{event:x}_editor_child")
                guard.close()

    def test_renderer_sibling_name_exception_requires_bound_thread_and_client_child(self):
        with patch.object(delivery, "foreground_window", return_value=123), \
                patch.object(delivery.ctypes, "WinDLL") as dll:
            dll.return_value.IsChild.return_value = 1
            for bound, hwnd, obj, child in ((False, 125, -4, -7), (True, 125, 0, 0),
                                            (True, 123, -4, -7), (True, 125, -4, 0),
                                            (True, 0, -4, -7)):
                guard = delivery.DestinationGuard().start()
                guard.verified_accessible_edit = bound
                guard._callback(1, 0x800C, hwnd, obj, child, 88, 0)
                self.assertFalse(guard.unchanged())
                guard.close()

    def test_failed_unhook_keeps_native_callback_alive_but_blocked(self):
        with patch.object(delivery, "foreground_window", return_value=123), \
             patch.object(delivery.ctypes, "WinDLL") as dll:
            dll.return_value.SetWinEventHook.side_effect = range(1, 6)
            dll.return_value.UnhookWinEvent.side_effect = [0, 1, 1, 1, 1, 1]
            guard = delivery.DestinationGuard().start()
            self.assertIn(guard, delivery._LIVE_GUARDS)
            guard.close()
            self.assertFalse(guard.unchanged())
            self.assertIsNotNone(guard._callback)
            self.assertIn(guard, delivery._LIVE_GUARDS)
            guard.close()
            self.assertNotIn(guard, delivery._LIVE_GUARDS)
            self.assertIsNone(guard._callback)

    def test_partial_hook_setup_fails_closed_and_unhooks(self):
        with patch.object(delivery, "foreground_window", return_value=123), \
             patch.object(delivery.ctypes, "WinDLL") as dll:
            dll.return_value.SetWinEventHook.side_effect = [99, 21, 0]
            guard = delivery.DestinationGuard().start()
            self.assertFalse(guard.unchanged())
            self.assertEqual(dll.return_value.UnhookWinEvent.call_count, 2)

    def test_missing_hook_blocks_even_if_same_window(self):
        with patch.object(delivery, 'foreground_window', return_value=123), \
             patch.object(delivery.ctypes, 'WinDLL') as dll:
            dll.return_value.SetWinEventHook.return_value = 0
            guard = delivery.DestinationGuard().start()
            self.assertFalse(guard.unchanged())

    def test_hook_exception_blocks_paste(self):
        with patch.object(delivery, 'foreground_window', return_value=123), \
             patch.object(delivery.ctypes, 'WinDLL', side_effect=OSError):
            guard = delivery.DestinationGuard().start()
            self.assertFalse(guard.unchanged())

    def test_unstarted_or_closed_guard_never_authorizes(self):
        with patch.object(delivery, 'foreground_window', return_value=123):
            guard = delivery.DestinationGuard()
            self.assertFalse(guard.unchanged())

    def test_window_switch_invalidates_working_hook(self):
        with patch.object(delivery, 'foreground_window', return_value=123), \
             patch.object(delivery.ctypes, 'WinDLL') as dll:
            dll.return_value.SetWinEventHook.return_value = 1
            guard = delivery.DestinationGuard().start()
            self.assertTrue(guard.unchanged())
            guard._callback(1, 3, 456, 0, 0, 0, 0)
            self.assertFalse(guard.unchanged())
            guard.close()
