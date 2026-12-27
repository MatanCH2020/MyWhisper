"""Replay the public Hebrew fixture, without microphone, personal data or cloud.

Pass the FLEURS he_il test directory. Default: hidden native EDIT with mocked
focus. --codex: ONLY an already focused, empty MyWhisper thread in Codex.
No click, focus request, clipboard operation, Enter or real cloud request.
"""
import argparse
import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["HF_HUB_OFFLINE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from PySide6.QtCore import QObject, QEvent
from PySide6.QtWidgets import QApplication
from config import DEFAULTS
from delivery import DestinationGuard
from live_field import Snapshot
from live_session import LiveSession
from recorder import Recorder
from transcriber import Transcriber
from ui import AppUI
from win_live import WinField, editor_style
from faster_whisper.audio import decode_audio
from faster_whisper.vad import get_speech_timestamps, VadOptions


class Monitor(QObject):
    shows = 0

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show and obj.isWidgetType() and obj.isWindow():
            self.shows += 1
        return False


@contextmanager
def destination(codex):
    if codex:
        from uia_live import AccessibleField
        guard = DestinationGuard().start()
        try:
            if not guard.unchanged() or editor_style(guard.window, True) != "development":
                raise SystemExit("No active development editor")
            guard.probing_edit = True
            try:
                field = AccessibleField(guard.window)
            except ValueError:
                raise SystemExit("No focused Codex editor") from None
            if not (field.whole_draft and field.frame and field.profile == "development"
                    and "mywhisper" in field.docname.lower() and guard.unchanged()
                    and field.snapshot() == Snapshot("", 0, 0)):
                raise SystemExit("Requires an empty focused MyWhisper thread in Codex")
            guard.verified_accessible_edit = True
            guard.probing_edit = False
            yield guard, field
        finally:
            guard.close()
    else:
        user = c.WinDLL("user32")
        user.CreateWindowExW.restype = w.HWND
        user.DestroyWindow.argtypes = [w.HWND]
        handle = user.CreateWindowExW(0, "EDIT", "", 0x80800080, 0, 0, 400, 40, None, None, None, None)
        if not handle:
            raise OSError("Could not create EDIT")
        try:
            with patch("win_live.focus", return_value=SimpleNamespace(focus=handle)):
                yield SimpleNamespace(unchanged=lambda: True), WinField(handle)
        finally:
            user.DestroyWindow(handle)


def trial(qt, model, samples, codex, prefix, expected):
    onset = get_speech_timestamps(samples, VadOptions(speech_pad_ms=0))[0]["start"]/16000
    mic = Recorder()
    mic.recording, mic._capture_rate, mic._stream = True, 16000, Mock()
    cfg = dict(DEFAULTS, bidi_isolate=False, clipboard_history=False, chatgpt_enabled=True,
               chatgpt_model="synthetic", chatgpt_live_rewrite=False)
    ui = AppUI(cfg, lambda: 0, Mock(), lambda: [], Mock(), Mock(), Mock())
    ui.copy_to_clipboard = Mock(return_value=False)
    auth = SimpleNamespace(enabled=True, generation=1, lock=threading.RLock(), data={"active":"test"})
    editor = Mock()
    edited = expected.rstrip(".") + "!"
    editor.edit.return_value = SimpleNamespace(status="edited", text=edited)
    app = SimpleNamespace(ui=ui, config=cfg, transcriber=model, recorder=mic, chatgpt=auth,
                          text_editor=editor, _finish_transcription=Mock(), _dictation_notice=Mock(),
                          cancel_recording=Mock())
    monitor = Monitor()
    qt.installEventFilter(monitor)
    with ExitStack() as stack:
        stack.callback(qt.removeEventFilter, monitor)
        save = stack.enter_context(patch("live_session.history.add"))
        for name, kw in (("apply", dict(side_effect=lambda s:s)), ("bias_terms", dict(return_value="")),
                         ("english_terms", dict(return_value=[]))):
            stack.enter_context(patch("live_session.corrections."+name, **kw))
        guard, field = stack.enter_context(destination(codex))
        empty = Snapshot("", 0, 0)
        if prefix:
            field.replace(empty, 0, 0, prefix)
        initial = Snapshot(prefix, len(prefix), len(prefix))
        if field.snapshot() != initial or not guard.unchanged():
            raise SystemExit("Unverified test field")
        ui.set_overlay_state("recording")
        session = app._live = LiveSession(app, guard, target=field)
        start = time.monotonic()
        times, previous, revisions, offset = [], "", 0, 0
        stopped = None
        try:
            while session.active and time.monotonic()-start < 40:
                qt.processEvents()
                elapsed = time.monotonic()-start
                while offset < len(samples) and elapsed >= min(offset+800, len(samples))/16000:
                    block = samples[offset:offset+800, None]
                    mic._callback(block, len(block), None, None)
                    offset += len(block)
                if session.draft.detached or session.draft.manual or not guard.unchanged():
                    raise SystemExit("Editor changed or unavailable: " + session.draft.reason)
                if previous != session.draft.written:
                    new = session.draft.written
                    if field.snapshot().text != (prefix + " " + new).strip():
                        raise SystemExit("Unexpected editor readback")
                    if mic.recording:
                        times.append(elapsed)
                        revisions += int(not new.startswith(previous))
                    previous = new
                if mic.recording and offset == len(samples):
                    stopped = time.monotonic()
                    ui.set_overlay_state("transcribing")
                    session.stop(mic.stop(raw=True), False)
                time.sleep(.004)
            finished = time.monotonic()
            ui.set_overlay_state("idle")
            for _ in range(25):
                qt.processEvents()
                time.sleep(.01)
            assert previous == edited and not session.active and len(times) >= 2 and revisions
            assert field.snapshot() == session.draft.expected and not monitor.shows
            save.assert_called_once()
            editor.edit.assert_called_once()
            ui.copy_to_clipboard.assert_not_called()
            print(json.dumps(dict(test="Codex" if codex else "EDIT", seeded=bool(prefix),
                                  first_ms=round((times[0]-onset)*1000), early=len(times),
                                  gaps_ms=[round((b-a)*1000) for a,b in zip(times,times[1:])],
                                  revisions=revisions, verified=session.draft.updates,
                                  end_ms=round((finished-stopped)*1000), windows=monitor.shows)), flush=True)
        finally:
            if session.active:
                session.cancel()
            else:
                session.draft.cancel()
            if guard.unchanged() and field.snapshot() == initial and prefix:
                field.replace(initial, 0, len(prefix), "")
            if not guard.unchanged() or field.snapshot() != empty:
                print("cleanup", session.draft.reason)
                raise SystemExit("Cleanup unverified, check test field")
            ui._overlay.deleteLater()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--codex", action="store_true")
    parser.add_argument("--gain", type=float, choices=(1.0, .5, .25), default=1.0)
    args = parser.parse_args()
    qt = QApplication([])
    if args.codex:
        with destination(True):
            pass
    samples = decode_audio(str(args.fixtures / "10021985945417760756.wav"))
    samples *= args.gain
    model = Transcriber(dict(DEFAULTS, device="cuda"))
    model.load()
    expected = model.transcribe(samples)
    assert expected
    for prefix in ("", "בדיקה"):
        trial(qt, model, samples, args.codex, prefix, expected)
