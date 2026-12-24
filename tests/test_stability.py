"""Regression tests for real failure paths; no microphone/GPU/clipboard access."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication, QLabel
import config
import corrections
import history
import clips
import main
import paste
import winclipboard
import recorder
import safe_json
from clipwatch import ClipboardWatcher

qapp = QApplication.instance() or QApplication([])


class PersistenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / "data.json"
        self.notices = []
        self.handler = safe_json._handler
        safe_json.set_error_handler(self.notices.append)

    def tearDown(self):
        safe_json._handler = self.handler
        self.tmp.cleanup()

    def test_replace_failure_preserves_original_and_removes_temp(self):
        self.path.write_text('{"old":1}')
        with patch.object(safe_json.os, "replace", side_effect=PermissionError):
            self.assertFalse(safe_json.atomic_save(self.path, {"new": 2}))
        self.assertEqual(json.loads(self.path.read_text()), {"old": 1})
        self.assertEqual(list(self.root.glob("*.tmp")), [])
        self.assertTrue(self.notices)

    def test_serialization_failure_preserves_original(self):
        self.path.write_text("[]")
        self.assertFalse(safe_json.atomic_save(self.path, {"bad": float("inf")}))
        self.assertEqual(self.path.read_text(), "[]")
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_corrupt_history_is_backed_up_before_next_add(self):
        self.path.write_text("{broken")
        with patch.object(history, "HISTORY_PATH", self.path):
            self.assertEqual(history.load(), [])
            self.assertTrue(history.add("recovered"))
        backups = list(self.root.glob("*.corrupt-*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), "{broken")

    def test_failed_backup_blocks_destructive_recovery(self):
        self.path.write_text("{broken")
        with patch.object(safe_json.shutil, "copy2", side_effect=PermissionError):
            safe_json.read_json(self.path, [])
            self.assertFalse(safe_json.atomic_save(self.path, []))
        self.assertEqual(self.path.read_text(), "{broken")

    def test_history_does_not_report_failed_delete(self):
        with patch.object(history, "HISTORY_PATH", self.path):
            history.add("keep")
            cid = history.load()[0]["id"]
            with patch.object(safe_json.os, "replace", side_effect=PermissionError):
                self.assertIsNone(history.delete(cid))
            self.assertEqual(history.load()[0]["text"], "keep")

    def test_clear_removes_deleted_image_orphans(self):
        with patch.object(clips, "CLIPS_PATH", self.path), patch.object(clips, "IMAGE_DIR", self.root / "images"):
            def save(path):
                path.write_bytes(b"synthetic image")
                return True
            entry = clips.add_image(save)
            clips.delete(entry["id"])
            self.assertTrue(clips.clear())
            self.assertFalse(Path(entry["path"]).exists())

    def test_image_eviction_waits_for_committed_index(self):
        with patch.object(clips, "CLIPS_PATH", self.path), patch.object(clips, "IMAGE_DIR", self.root / "images"), patch.object(clips, "MAX_IMAGES", 1):
            def save(path):
                path.write_bytes(b"image")
                return True
            first = clips.add_image(save)
            with patch.object(safe_json.os, "replace", side_effect=PermissionError):
                self.assertIsNone(clips.add_image(save))
            self.assertTrue(Path(first["path"]).exists())
            self.assertEqual(len(clips.load()), 1)

    def test_no_deletion_outside_image_directory(self):
        self.path.write_text("keep")
        with patch.object(clips, "IMAGE_DIR", self.root / "images"):
            self.assertFalse(clips._remove_file(self.path))
        self.assertTrue(self.path.exists())

    def test_invalid_configuration_recovers(self):
        for payload in ('null', '[1]', '{"beam_size":1e999}', '{"clipboard_restore_delay":1e999}',
                        '{"sounds":"false","theme":null,"max_record_seconds":-1}'):
            with self.subTest(payload=payload), patch.object(config, "CONFIG_PATH", self.path):
                self.path.write_text(payload)
                loaded = config.load_config()
                self.assertEqual(loaded["beam_size"], config.DEFAULTS["beam_size"])
                self.assertEqual(loaded["clipboard_restore_delay"], 0.5)
                self.assertIs(loaded["sounds"], True)

    def test_config_preserves_unknown_keys(self):
        with patch.object(config, "CONFIG_PATH", self.path):
            self.assertTrue(config.save_config({"future": [1, 2], "theme": "light"}))
            self.assertEqual(config.load_config()["future"], [1, 2])

    def test_correction_snapshot_survives_concurrent_removal(self):
        with patch.object(corrections, "CORRECTIONS_PATH", self.path), patch.object(corrections, "DICTIONARY_PATH", self.root / "dict.json"):
            corrections._corr_cache.update(mtime=-1.0, data={})
            corrections._dict_cache.update(mtime=-1.0, list=[], set=set())
            corrections.add_correction("mistake", "fix")
            compile_real = corrections.re.compile
            class Interleave:
                def __init__(self, pattern):
                    self.pattern = compile_real(pattern)
                def sub(self, fn, text):
                    corrections.remove_correction("mistake")
                    return self.pattern.sub(fn, text)
            with patch.object(corrections.re, "compile", side_effect=Interleave):
                self.assertEqual(corrections.apply("mistake"), "fix")


class RecorderTest(unittest.TestCase):
    def test_start_failure_closes_stream_and_next_start_works(self):
        stream = MagicMock()
        stream.start.side_effect = [RuntimeError("unplugged"), None]
        with patch.object(recorder.sd, "InputStream", return_value=stream), patch.object(recorder, "resolve_device", return_value=None):
            rec = recorder.Recorder()
            with self.assertRaises(RuntimeError):
                rec.start()
            self.assertIsNone(rec._stream)
            stream.close.assert_called_once()
            rec.start()
            self.assertTrue(rec.recording)
            rec.stop()

    def test_monitor_stop_failure_still_closes(self):
        monitor = recorder.MicMonitor()
        stream = MagicMock()
        stream.stop.side_effect = RuntimeError
        monitor._stream = stream
        monitor.stop()
        stream.close.assert_called_once()
        self.assertIsNone(monitor._stream)


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.app = main.Mywishper.__new__(main.Mywishper)
        QObject.__init__(self.app)
        a = self.app
        a._closing = a._updating = a._loading = False
        a._lock = threading.Lock()
        a._state = main.State.IDLE
        a.recorder, a.transcriber, a.tray, a.ui = (MagicMock() for _ in range(4))
        a.hotkeys = MagicMock()
        a._fullscreen_paused = False
        a.recorder.recording = False
        a.recorder.start.side_effect = lambda: setattr(a.recorder, "recording", True)
        a.recorder.stop.side_effect = lambda: setattr(a.recorder, "recording", False)
        a.transcriber.is_loaded.return_value = True
        a._model_ever_ready = True
        a._last_used = time.monotonic()
        a._esc_hook = a._max_timer = None
        a.config = {"max_record_seconds": 0, "idle_release_minutes": 0, "release_on_fullscreen": True}
        self.sounds = patch.object(main, "sounds").start()
        self.addCleanup(patch.stopall)
        patch.object(main, "TempHotkey").start()
        # Never register a real WinEvent callback on the desktop from a fake
        # recording. A mocked stop skips the production unhook path entirely.
        self.guard = self.enterContext(patch.object(main, "DestinationGuard"))
        patch.object(main, "foreground_is_fullscreen", return_value=False).start()

    def test_fullscreen_does_not_unload_while_recording(self):
        self.app._start_recording()
        self.assertEqual(self.app._state, main.State.RECORDING)
        with patch.object(main, "foreground_is_fullscreen", return_value=True), \
             patch.object(main.threading, "Thread"):
            self.app._resource_poll()
        self.app.transcriber.unload.assert_not_called()
        self.assertEqual(self.app._state, main.State.TRANSCRIBING)
        self.app.hotkeys.pause.assert_called_once()

    def test_initial_load_failure_can_be_retried(self):
        self.app._model_ever_ready = False
        self.app.transcriber.is_loaded.return_value = False
        self.app._start_load_async = MagicMock()
        self.app.toggle()
        self.app._start_load_async.assert_called_once()
        self.app.recorder.start.assert_not_called()

    def test_extra_toggles_while_transcribing_are_ignored(self):
        self.app._state = main.State.TRANSCRIBING
        self.app.toggle()
        self.app.toggle()
        self.app.recorder.start.assert_not_called()
        self.app.recorder.stop.assert_not_called()

    def test_gpu_retry_only_starts_with_new_recording(self):
        self.app.transcriber.cuda_retry_due.return_value = True
        with patch.object(main.threading, "Thread") as thread:
            self.app.toggle()
            thread.assert_called_once_with(target=self.app._load_model, daemon=True)
            self.app.recorder.start.assert_called_once()
            self.guard.return_value.start.assert_called_once()
            self.app._loading = False
            with patch.object(self.app, "_stop_and_transcribe") as stop:
                self.app.toggle()
                stop.assert_called_once()
            thread.assert_called_once()

    def test_auto_stop_failure_recovers(self):
        self.app._state = main.State.RECORDING
        self.app.recorder.recording = True
        self.app.recorder.stop.side_effect = RuntimeError
        self.app._auto_stop()
        self.assertEqual(self.app._state, main.State.IDLE)

    def test_worker_completion_is_queued_to_gui_thread(self):
        self.app._state = main.State.TRANSCRIBING
        self.app._worker_finished.connect(self.app._finish_transcription)
        t = threading.Thread(target=self.app._worker_finished.emit)
        t.start(); t.join()
        self.assertEqual(self.app._state, main.State.TRANSCRIBING)
        qapp.processEvents()
        self.assertEqual(self.app._state, main.State.IDLE)


class PasteTest(unittest.TestCase):
    def test_windows_finishes_text_formats_on_close_before_paste(self):
        for conflict in (None, "other_owner", "during_owner_check", "unavailable"):
            with self.subTest(conflict=conflict):
                generation = 5
                seen = []

                def replace(formats):
                    nonlocal generation
                    generation += 2

                def close():
                    nonlocal generation
                    generation = 0 if conflict == "unavailable" else generation + 3
                    return True

                def owner():
                    nonlocal generation
                    if conflict == "during_owner_check":
                        generation += 1
                    return 456 if conflict == "other_owner" else 123

                with patch.object(winclipboard, "_create", return_value=123), \
                     patch.object(winclipboard, "_destroy"), \
                     patch.object(winclipboard, "_open", return_value=True), \
                     patch.object(winclipboard, "_close", side_effect=close), \
                     patch.object(winclipboard, "_owner", side_effect=owner), \
                     patch.object(winclipboard, "_sequence", side_effect=lambda: generation), \
                     patch.object(winclipboard.WindowsClipboard, "_snapshot", return_value=[]), \
                     patch.object(winclipboard.WindowsClipboard, "_replace", side_effect=replace) as write, \
                     patch.object(paste, "_key") as key, patch.object(paste.time, "sleep"):
                    result = paste.paste_text("תמלול Windows", on_clipboard_write=seen.append)

                if conflict is None:
                    self.assertIs(result, True)
                    key.assert_any_call(paste._VK_V)
                    self.assertEqual(seen, [7, 10, 12, 15])
                    self.assertEqual(write.call_count, 2)
                else:
                    self.assertIs(result, paste.CLIPBOARD_CHANGED)
                    key.assert_not_called()
                    self.assertEqual(seen, [7])
                    self.assertEqual(write.call_count, 1)

    def test_paste_and_restore_publish_generations_inside_clipboard_lock(self):
        from contextlib import contextmanager
        inside, seen = [], []
        sequence = 8
        @contextmanager
        def opened():
            inside.append(True)
            try:
                yield
            finally:
                inside.pop()
        def replace(formats):
            nonlocal sequence
            self.assertTrue(inside)
            sequence += 1
        def record(generation):
            self.assertTrue(inside)
            seen.append(generation)
        with patch.object(winclipboard.WindowsClipboard, "__enter__", lambda obj: obj), \
             patch.object(winclipboard.WindowsClipboard, "__exit__", lambda *args: None), \
             patch.object(winclipboard.WindowsClipboard, "opened", side_effect=opened), \
             patch.object(winclipboard.WindowsClipboard, "_snapshot", return_value=[(13, b"old")]), \
             patch.object(winclipboard.WindowsClipboard, "_replace", side_effect=replace), \
             patch.object(winclipboard, "_sequence", side_effect=lambda: sequence), \
             patch.object(paste, "_key"), patch.object(paste.time, "sleep"):
            self.assertTrue(paste.paste_text("fixture", on_clipboard_write=record))
        self.assertEqual(seen, [9, 10])

    def test_rollback_generations_are_tracked_and_unrelated_copy_is_not(self):
        from contextlib import nullcontext
        seen = []
        clipboard = winclipboard.WindowsClipboard(on_write=seen.append)
        clipboard.opened = nullcontext
        clipboard._snapshot = MagicMock(return_value=[(13, b"old")])
        clipboard._replace = MagicMock(side_effect=[OSError("partial write"), None])
        with patch.object(winclipboard, "_sequence", side_effect=[1, 2, 2, 3, 4]):
            with self.assertRaises(OSError):
                clipboard.write_text("fixture")
            self.assertFalse(clipboard.restore([], 3))
        self.assertEqual(seen, [2, 3])

    def test_sequence_check_accepts_only_matching_nonzero_values(self):
        clipboard = winclipboard.WindowsClipboard()
        with patch.object(winclipboard, "_sequence", return_value=10) as current:
            self.assertFalse(clipboard.matches_sequence(0))
            current.assert_not_called()
            self.assertTrue(clipboard.matches_sequence(10))
            self.assertFalse(clipboard.matches_sequence(11))
            current.return_value = 0
            self.assertFalse(clipboard.matches_sequence(10))

    def test_native_restore_checks_sequence_inside_clipboard_lock(self):
        clipboard = winclipboard.WindowsClipboard()
        inside = []
        from contextlib import contextmanager
        @contextmanager
        def opened():
            inside.append(True)
            try:
                yield
            finally:
                inside.pop()
        def sequence():
            self.assertTrue(inside)
            return 12
        clipboard.opened = opened
        clipboard._replace = MagicMock()
        before = [(13, b"text"), (8, b"image"), (50000, b"privacy marker")]
        with patch.object(winclipboard, "_sequence", side_effect=sequence):
            self.assertFalse(clipboard.restore(before, 11))
            clipboard._replace.assert_not_called()
            self.assertTrue(clipboard.restore(before, 12))
            clipboard._replace.assert_called_once_with(before)

    def test_preserves_full_snapshot_and_skips_new_user_copy(self):
        snapshot = [(13, b"old text"), (8, b"image"), (50000, b"secret marker")]
        for user_copy in (False, True):
            clipboard = MagicMock()
            clipboard.write_text.return_value = (snapshot, 10)
            state = {"sequence": 10, "value": "dictation"}
            clipboard.matches_sequence.side_effect = lambda sequence: state["sequence"] == sequence
            delivered = []
            def key(vk, up=False):
                if vk == paste._VK_V and not up:
                    delivered.append(state["value"])
            def restore(before, sequence):
                if sequence != state["sequence"]:
                    return False
                state["value"] = before
                return True
            clipboard.restore.side_effect = restore
            def sleep(delay):
                if delay >= 0.1 and user_copy:
                    state.update(sequence=11, value="new copy")
            with patch.object(paste, "WindowsClipboard") as factory, patch.object(paste, "_key", side_effect=key), patch.object(paste.time, "sleep", side_effect=sleep):
                factory.return_value.__enter__.return_value = clipboard
                paste.paste_text("dictation", True)
            self.assertEqual(delivered, ["dictation"])
            self.assertEqual(state["value"], "new copy" if user_copy else snapshot)

    def test_copy_before_injection_aborts_and_preserves_new_copy(self):
        for preserve in (True, False):
            for current in (11, 0):
                with self.subTest(preserve=preserve, sequence=current):
                    clipboard = MagicMock()
                    state = {"sequence": 9, "value": "A"}
                    def write(text, preserve):
                        snapshot = state["value"] if preserve else None
                        state.update(sequence=10, value=text)
                        return snapshot, 10
                    def still_current(sequence):
                        return bool(sequence and state["sequence"] == sequence)
                    def restore(snapshot, sequence):
                        if still_current(sequence):
                            state["value"] = snapshot
                    def sleep(delay):
                        if delay == 0.05:
                            state.update(sequence=current, value="C")
                    clipboard.write_text.side_effect = write
                    clipboard.matches_sequence.side_effect = still_current
                    clipboard.restore.side_effect = restore
                    with patch.object(paste, "WindowsClipboard") as factory, patch.object(paste, "_key") as key, patch.object(paste.time, "sleep", side_effect=sleep):
                        factory.return_value.__enter__.return_value = clipboard
                        result = paste.paste_text("B", preserve, destination_check=lambda: True)
                        self.assertIs(result, paste.CLIPBOARD_CHANGED)
                        key.assert_not_called()
                    self.assertEqual(state["value"], "C")

    def test_no_restore_when_disabled(self):
        with patch.object(paste, "WindowsClipboard") as factory, patch.object(paste, "_key"), patch.object(paste.time, "sleep"):
            clipboard = factory.return_value.__enter__.return_value
            clipboard.write_text.return_value = (None, 10)
            clipboard.matches_sequence.return_value = True
            paste.paste_text("dictation", False)
            clipboard.restore.assert_not_called()


class AsyncClipboardTest(unittest.TestCase):
    def test_clear_invalidates_copies_already_waiting_in_queue(self):
        watcher = ClipboardWatcher()
        queued = []
        real_executor = watcher._executor
        watcher._executor = MagicMock()
        watcher._executor.submit.side_effect = queued.append
        save = MagicMock(return_value=True)
        try:
            watcher._persist(save, "old queued copy")
            with patch.object(clips, "clear", return_value=True) as clear:
                self.assertTrue(watcher.clear_history())
                clear.assert_called_once()
            queued[0]()
            save.assert_not_called()
            watcher._persist(save, "new copy")
            queued[1]()
            save.assert_called_once()
        finally:
            watcher._executor = real_executor
            watcher.close()

    def test_persistence_does_not_block_gui_and_failure_allows_retry(self):
        entered, release = threading.Event(), threading.Event()
        watcher = ClipboardWatcher()
        def slow():
            entered.set()
            release.wait(2)
            return None
        try:
            watcher._last_text = "copy"
            watcher._persist(slow, "copy")
            self.assertTrue(entered.wait(1))
            self.assertFalse(release.is_set())  # the call returned while the writer waits
            release.set()
            watcher.close()
            qapp.processEvents()
            self.assertIsNone(watcher._last_text)
        finally:
            release.set()
            watcher.close()


class PartialDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.app = a = main.Mywishper.__new__(main.Mywishper)
        QObject.__init__(a)
        a.config = {"chatgpt_enabled": True, "clipboard_history": True}
        a.recorder, a.transcriber, a.ui, a.tray, a.text_editor = (MagicMock() for _ in range(5))
        a.transcriber.transcribe.return_value = "טקסט לבדיקה"
        a._destination_guard, a._esc_hook, a._max_timer = MagicMock(), None, None
        a._lock = threading.Lock()
        a._state = main.State.RECORDING
        a.recorder.recording = True
        a.recorder.last_capture_partial = True
        a.recorder.stop.return_value = [0.25]
        self.addCleanup(patch.stopall)
        patch.object(main, "foreground_is_fullscreen", return_value=False).start()
        patch.object(main, "sounds").start()
        self.save = patch.object(main.history, "add", return_value=True).start()
        self.clips = patch.object(main.clips, "add_text").start()
        self.paste = patch.object(main, "paste_text").start()
        patch.object(main.corrections, "apply", side_effect=lambda x: x).start()
        self.run = patch.object(main.threading, "Thread").start()

    def execute_worker(self):
        params = self.run.call_args.kwargs
        params["target"](*params["args"], **params["kwargs"])

    def test_stop_saves_partial_once_without_cloud_clipboard_or_paste(self):
        self.app._stop_and_transcribe()
        self.execute_worker()
        self.save.assert_called_once_with("טקסט לבדיקה", partial=True)
        self.app.ui.notify_transcription.assert_called_once()
        self.assertIn("תמלול חלקי נשמר", self.app.tray.notify.call_args.args[1])
        self.clips.assert_not_called()
        self.paste.assert_not_called()
        self.app.text_editor.edit.assert_not_called()

    def test_automatic_stop_with_empty_partial_take(self):
        self.app.recorder.stop.return_value = []
        self.app._auto_stop()
        self.execute_worker()
        self.app.transcriber.transcribe.assert_not_called()
        self.save.assert_not_called()
        self.paste.assert_not_called()
        self.assertIn("לא נמצא דיבור", self.app.tray.notify.call_args.args[1])

    def test_failed_history_write_is_reported_without_paste(self):
        self.save.return_value = False
        self.app._stop_and_transcribe()
        self.execute_worker()
        self.app.ui.notify_transcription.assert_not_called()
        self.paste.assert_not_called()
        self.assertIn("לא נשמר", self.app.tray.notify.call_args.args[1])

    def test_partial_badge_is_separate_from_dictated_text(self):
        from theme import LIGHT
        from ui import HistoryCard
        win = MagicMock()
        win.p = LIGHT
        win.card_html.return_value = "טקסט לבדיקה"
        card = HistoryCard(win, "synthetic", "טקסט לבדיקה", "12:00", partial=True)
        self.assertIn("12:00 · תמלול חלקי", [label.text() for label in card.findChildren(QLabel)])
        card._copy.click()
        win.copy_text.assert_called_once_with("טקסט לבדיקה")

    def test_cancel_still_discards(self):
        self.app.cancel_recording()
        self.assertEqual(self.app._state, main.State.IDLE)
        self.app.recorder.stop.assert_called_once()
        self.run.assert_not_called()
        self.save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
