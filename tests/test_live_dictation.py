"""Synthetic tests. No accounts, microphone, clipboard, existing apps or models."""
import os
from pathlib import Path
import sys
import threading
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from PySide6.QtWidgets import QApplication
from live_audio import LiveDecoder, AudioWorker, Segment, without_overlap
from live_field import Draft, InputBusy, Snapshot, index, utf16
from live_privacy import screen, account_binding, live_consent
from live_session import LiveSession
from typing import NamedTuple


class EditResult(NamedTuple):
    """Mirror only the two attributes used by the offline session, including on Mac."""
    text: str
    status: str

APP = QApplication.instance() or QApplication([])


class Guard:
    def __init__(self):
        self.ok = True

    def start(self):
        return self

    def close(self):
        self.ok = False

    def unchanged(self):
        return self.ok


class Field:
    def __init__(self, text="", pos=None, insert_only=False):
        self.insert_only = insert_only
        self.writes = 0
        self.move(text, len(text) if pos is None else pos)

    def move(self, text, pos):
        self.value = Snapshot(text, pos, pos)

    def snapshot(self):
        return self.value

    def replace(self, expected, start, end, text):
        assert self.value == expected
        self.writes += 1
        self.move(expected.text[:start] + text + expected.text[end:], start + len(text))


class FieldTest(unittest.TestCase):
    def test_edit_cancel_keeps_prefix_and_suffix(self):
        field = Field("היי 👋 במשרד", 5)
        d = Draft(field, Guard())
        d.update("דני")
        d.update("דן שלום")
        self.assertEqual(field.value.text, "היי 👋 דן שלום במשרד")
        d.cancel()
        self.assertEqual(field.value.text, "היי 👋 במשרד")
        self.assertEqual(index("א👋ב", utf16("א👋")), 2)
        with self.assertRaises(ValueError):
            index("א👋ב", 2)

    def test_move_caret_and_cancel_separate_spans(self):
        field = Field("ניפגש מחר במשרד")
        d = Draft(field, Guard())
        d.update("שלי")
        field.move(field.value.text, len("ניפגש מחר"))
        d.poll()
        d.update("שלי בשעה עשר")
        self.assertEqual(field.value.text, "ניפגש מחר בשעה עשר במשרד שלי")
        d.cancel()
        self.assertEqual(field.value.text, "ניפגש מחר במשרד")

    def test_cancel_after_inserting_inside_previous_draft(self):
        field = Field("קודם")
        draft = Draft(field, Guard())
        draft.update("אחת שלוש")
        field.move(field.value.text, len("קודם אחת"))
        draft.update("אחת שלוש שתיים")
        self.assertEqual(field.value.text, "קודם אחת שתיים שלוש")
        draft.cancel()
        self.assertEqual(field.value.text, "קודם")

    def test_manual_change_protected(self):
        field = Field("היי")
        d = Draft(field, Guard())
        d.update("דניאל")
        field.move("היי דני", len("היי דני"))
        d.update("דניאל ניפגש בחמש")
        self.assertEqual(field.value.text, "היי דני ניפגש בחמש")
        d.cancel()
        self.assertEqual(field.value.text, "היי דני")

    def test_away_and_back_does_not_resume(self):
        field, guard = Field(), Guard()
        d = Draft(field, guard)
        d.update("שלום")
        guard.ok = False
        d.update("שלום עולם")
        self.assertEqual(field.value.text, "שלום")
        self.assertEqual(d.pending, "עולם")
        guard.ok = True
        d.poll()
        self.assertTrue(d.detached)
        self.assertEqual(field.value.text, "שלום")

    def test_rewritten_prefix_after_caret_move_requires_review(self):
        field = Field("קיים")
        d = Draft(field, Guard())
        d.update("דני ניפגש")
        field.move(field.value.text, 0)
        d.update("שלום דני, ניפגש מחר")
        self.assertTrue(d.detached and d.uncertain)
        self.assertEqual(field.value.text, "קיים דני ניפגש")
        self.assertEqual(field.writes, 1)

    def test_prosemirror_can_revise_only_its_own_text(self):
        for original in ("", "טקסט קיים"):
            field = Field(original)
            field.whole_draft = True
            field.replace = Mock(wraps=field.replace)
            d = Draft(field, Guard())
            d.update("בדיקת הכתבה")
            d.update("בדיקת תמלול")
            self.assertGreaterEqual(field.replace.call_args.args[1], len(original))
            self.assertTrue(field.value.text.startswith(original))
            self.assertTrue(field.value.text.endswith("בדיקת תמלול"))
            d.cancel()
            self.assertEqual(field.value.text, original)

    def test_insert_only_final_once(self):
        field = Field("שלום", insert_only=True)
        d = Draft(field, Guard())
        d.update("דניאל")
        d.update("דני")
        self.assertEqual(field.writes, 0)
        d.finish("דני")
        d.finish("דני")
        self.assertEqual(field.writes, 1)
        self.assertEqual(field.value.text, "שלום דני")

    def test_insert_only_changed_target(self):
        field = Field("שלום", insert_only=True)
        d = Draft(field, Guard())
        d.update("דני")
        field.move("אחר", 0)
        d.finish("דני")
        self.assertEqual(field.writes, 0)
        self.assertTrue(d.detached)

    def test_selected_text_untouched(self):
        field = Field("קיים")
        field.value = Snapshot("קיים", 0, 3)
        d = Draft(field, Guard())
        d.update("הכתבה")
        d.cancel()
        self.assertEqual(field.writes, 0)

    def test_confirmed_conversation_change_cannot_recover_after_return(self):
        from live_field import TargetChanged
        field = Field()
        draft = Draft(field, Guard())
        draft.update("בדיקה")
        with patch.object(field, "snapshot", side_effect=TargetChanged):
            draft.poll()
        draft.update("בדיקה חדשה")
        self.assertTrue(draft.detached)
        self.assertEqual(field.writes, 1)

    def test_lost_ack_reconciles_only_exact_readback(self):
        field = Field()
        def fail(*args):
            field.move("שלום", 4)
            raise TimeoutError
        field.replace = Mock(side_effect=fail)
        d = Draft(field, Guard())
        d.update("שלום")
        d.update("שלום עולם")
        self.assertEqual(d.written, "שלום")
        self.assertIsNotNone(d.inflight)
        self.assertEqual(field.replace.call_count, 2)


class DictationIntegration(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows cloud control")
    def test_classic_mid_recording_opt_in_is_bound_to_account(self):
        from PySide6.QtCore import QObject
        import main
        app = main.Mywishper.__new__(main.Mywishper)
        QObject.__init__(app)
        app._state = main.State.RECORDING
        app.ui, app.chatgpt = Mock(), Mock(generation=2)
        app.config = dict(chatgpt_enabled=True, chatgpt_model="test")
        app._classic_consent()
        self.assertIsNone(app._classic_allowed)
        confirm = app.ui.live_confirmation.call_args.args[0]
        app.chatgpt.generation += 1
        confirm("confirm")
        self.assertIsNone(app._classic_allowed)
        app._classic_consent()
        app.ui.live_confirmation.call_args.args[0]("confirm")
        self.assertEqual(app._classic_allowed, ("test", 3))

    def test_existing_install_keeps_account_choice_and_opt_out_across_restart(self):
        import config
        with tempfile.TemporaryDirectory() as folder, patch.object(config, "CONFIG_PATH", Path(folder)/"config.json"):
            self.assertTrue(config.load_config()["live_dictation"])
            config.save_config({"chatgpt_enabled": True, "hotkey": "ctrl+shift+d"})
            updated = config.load_config()
            self.assertTrue(updated["live_dictation"])
            self.assertFalse(updated["chatgpt_live_rewrite"])
            self.assertEqual(updated["hotkey"], "ctrl+shift+d")
            updated["live_dictation"] = False
            self.assertTrue(config.save_config(updated))
            self.assertFalse(config.load_config()["live_dictation"])

    @unittest.skipUnless(sys.platform == "win32", "Windows hotkey path")
    def test_hotkey_start_stop_then_escape_and_late_decode(self):
        from PySide6.QtCore import QObject
        import main
        from config import DEFAULTS
        app = main.Mywishper.__new__(main.Mywishper)
        QObject.__init__(app)
        app._lock = threading.RLock()
        app._state = main.State.IDLE
        app._closing = app._updating = app._fullscreen_paused = app._loading = False
        app._esc_hook = app._max_timer = app._live = None
        app.ui, app.tray, app.recorder, app.transcriber = Mock(), Mock(), Mock(), Mock()
        app.recorder.recording = False
        app.recorder.start.side_effect = lambda: setattr(app.recorder, "recording", True)
        def stop(**kwargs):
            app.recorder.recording = False
            return np.zeros(800, dtype=np.float32)
        app.recorder.stop.side_effect = stop
        app.recorder.take_live.return_value = ([], 16000)
        app.config = dict(DEFAULTS, clipboard_history=False)
        field = Field("התחלה")
        self.enterContext(patch("main.foreground_is_fullscreen", return_value=False))
        self.enterContext(patch("main.sounds"))
        self.enterContext(patch("main.TempHotkey"))
        self.enterContext(patch("main.DestinationGuard", Guard))
        self.enterContext(patch("live_session.current_field", return_value=field))
        self.enterContext(patch("live_session.corrections.bias_terms", return_value=""))
        self.enterContext(patch("live_session.corrections.english_terms", return_value=[]))
        self.enterContext(patch("live_session.corrections.apply", side_effect=lambda s: s))
        self.enterContext(patch("live_session.AudioWorker"))
        paste = self.enterContext(patch("main.paste_text"))
        history = self.enterContext(patch("live_session.history.add"))
        app.toggle()
        self.assertEqual(app._state, main.State.RECORDING)
        first = app._live
        first._decoded(Segment(0, "שלום", False, 120))
        self.assertEqual(field.value.text, "התחלה שלום")
        app.toggle()
        self.assertEqual(app._state, main.State.TRANSCRIBING)
        app.recorder.stop.assert_called_once_with(raw=True)
        first._decoded(Segment(0, "שלום.", True, 800, True))
        self.assertEqual(app._state, main.State.IDLE)
        app.toggle()
        second = app._live
        second._decoded(Segment(0, "חדש", False, 120))
        app.cancel_recording()
        second._decoded(Segment(0, "מאוחר", True, 200, True))
        self.assertEqual(app._state, main.State.IDLE)
        self.assertEqual(field.value.text, "התחלה שלום.")
        history.assert_called_once_with("שלום.")

        # A third press during final editing starts recording immediately.
        app.chatgpt = SimpleNamespace(enabled=True, generation=1, lock=threading.RLock(),
                                      data={"active": "test"})
        app.text_editor = Mock()
        app.config.update(chatgpt_enabled=True, chatgpt_model="synthetic")
        app.toggle()
        previous = app._live
        app.toggle()
        with patch("live_session.threading.Thread"):
            previous._decoded(Segment(0, "ראשון", True, 800, True))
        ticket = previous.ticket
        self.assertIsNotNone(ticket)
        app.toggle()
        self.assertTrue(ticket.cancelled.is_set())
        self.assertEqual(app._state, main.State.RECORDING)
        current = app._live
        current._decoded(Segment(0, "שני", False, 120))
        previous._edited(ticket, EditResult("לא רלוונטי", "edited"))
        self.assertIs(app._live, current)
        self.assertEqual(field.value.text, "התחלה שלום. ראשון שני")
        app.cancel_recording()
        self.assertEqual(field.value.text, "התחלה שלום. ראשון")
        paste.assert_not_called()
        with patch("live_session.current_field", side_effect=main.SecureInput):
            app.toggle()
        self.assertFalse(app.recorder.recording)
        self.assertEqual(app._state, main.State.IDLE)
        self.assertIsNone(app._live)


class LiveAudioTests(unittest.TestCase):
    def test_caret_split_is_an_audio_boundary_not_a_pause_or_stop(self):
        model = Mock(device="cuda")
        model.transcribe.side_effect = ["קודם", "חדש"]
        decoder = LiveDecoder(model, 16000)
        first, = decoder.split([np.ones(4000, dtype=np.float32)])
        second, = decoder.feed([np.ones(5000, dtype=np.float32)], final=True)
        self.assertEqual(first, Segment(0, "קודם", True, 4000, forced=True))
        self.assertEqual(second, Segment(1, "חדש", True, 9000, True))
        self.assertEqual([len(c.args[0]) for c in model.transcribe.call_args_list], [4000, 5000])

    def test_quiet_speech_between_pauses_and_low_background_noise(self):
        model = Mock()
        model.transcribe.return_value = "בדיקה"
        d = LiveDecoder(model, 16000)
        quiet = np.full(6400, .00045, dtype="float32")
        self.assertEqual(list(d.feed([quiet])), [])
        model.transcribe.assert_not_called()
        # A quiet voice well below the old fixed gate, with short gaps.
        speech = np.tile(np.repeat(np.array([.00004, .0008, .0007, .0009], dtype="float32"), 320), 5)
        self.assertFalse(list(d.feed([speech]))[0].closed)
        self.assertFalse(list(d.feed([speech]))[0].closed)
        self.assertTrue(list(d.feed([np.zeros(12800, dtype="float32")]))[0].closed)
        self.assertFalse(list(d.feed([speech]))[0].closed)
        self.assertTrue(list(d.feed([], True))[-1].final)

    def test_clipped_final_needs_a_fresh_matching_decode_of_the_whole_window(self):
        for check, expected in (("מחר בבוקר בתחנה ליד הבית", "מחר בבוקר בתחנה ליד הבית"),
                                ("משפט שונה לגמרי", "מחר."), (RuntimeError(), "מחר.")):
            model = Mock(device="cuda")
            model.transcribe.side_effect = ["מחר בבוקר בתחנה", "מחר.", check]
            d = LiveDecoder(model, 16000)
            list(d.feed([np.ones(8000, dtype="float32")]))
            final, = d.feed([np.ones(4000, dtype="float32")], final=True)
            self.assertEqual(final.text, expected)
            self.assertTrue(final.final)
            self.assertEqual(len(model.transcribe.call_args.args[0]), 12000)

    def test_trailing_silence_at_stop_needs_only_one_full_decode(self):
        model = Mock(device="cuda")
        model.transcribe.return_value = "משפט שלם"
        decoder = LiveDecoder(model, 16000)
        audio = np.r_[np.ones(16000), np.zeros(12800)].astype("float32")
        result, = decoder.feed([audio], final=True)
        self.assertEqual(result, Segment(0, "משפט שלם", True, len(audio), True))
        model.transcribe.assert_called_once()
        self.assertFalse(model.transcribe.call_args.kwargs["preview"])
        np.testing.assert_array_equal(model.transcribe.call_args.args[0], audio)

    def test_internal_pause_followed_by_speech_at_stop_keeps_both_segments(self):
        model = Mock(device="cuda")
        model.transcribe.side_effect = ["מחר", "ניפגש", "מחר ניפגש"]
        decoder = LiveDecoder(model, 16000)
        audio = np.r_[np.ones(16000), np.zeros(12800), np.ones(8000)].astype("float32")
        results = list(decoder.feed([audio], final=True))
        self.assertEqual([s.text for s in results if s.closed], ["מחר", "ניפגש"])
        self.assertEqual(results[-1].reconciled, "מחר ניפגש")

    def test_new_tail_is_visible_before_the_second_full_pass(self):
        model = Mock(device="cuda")
        model.transcribe.side_effect = ["מחר", "בבוקר", "מחר בבוקר."]
        decoder = LiveDecoder(model, 16000)
        voice = np.ones(8000, dtype="float32")
        first, = decoder.feed([voice, np.zeros(12800, dtype="float32")])
        self.assertTrue(first.closed)
        updates = decoder.feed([voice], final=True)
        tail = next(updates)
        self.assertEqual(tail, Segment(1, "בבוקר", False, 28800))
        self.assertEqual(model.transcribe.call_count, 2)
        final, = updates
        self.assertEqual(final, Segment(1, "בבוקר", True, 28800, True, "מחר בבוקר."))

    def test_optional_second_pass_failure_preserves_completed_local_segments(self):
        model = Mock(device="cuda")
        model.transcribe.side_effect = ["מחר", "בבוקר", RuntimeError("synthetic")]
        decoder = LiveDecoder(model, 16000)
        voice = np.ones(8000, dtype="float32")
        list(decoder.feed([voice, np.zeros(12800, dtype="float32")]))
        final = list(decoder.feed([voice], final=True))[-1]
        self.assertTrue(final.final)
        self.assertEqual(final.text, "בבוקר")
        self.assertEqual(final.reconciled, "")
        self.assertFalse(decoder.reference)

    def test_early_words_then_pause(self):
        model = Mock()
        model.transcribe.return_value = "שלום"
        d = LiveDecoder(model, 16000)
        x = np.ones(8000, dtype="float32")
        items = list(d.feed([x]))
        self.assertFalse(items[0].closed)
        self.assertTrue(model.transcribe.call_args.kwargs["preview"])
        items = list(d.feed([np.zeros(12800, dtype="float32")]))
        self.assertTrue(items[0].closed)
        self.assertFalse(model.transcribe.call_args.kwargs["preview"])
        self.assertTrue(list(d.feed([], True))[-1].final)

    def test_continuous_long_stream_and_overlap(self):
        model = Mock()
        model.transcribe.return_value = "לא לא מחר בבוקר"
        d = LiveDecoder(model, 16000)
        total = 0
        for _ in range(600):
            total += 16000
            list(d.feed([np.ones(16000, dtype="float32")]))
            self.assertLess(len(d.audio), d.window)
        self.assertEqual(list(d.feed([], True))[-1].end, total)
        self.assertEqual(without_overlap("כאן עכשיו", "כאן עכשיו שוב"), "שוב")
        self.assertEqual(without_overlap("לא", "לא מחר"), "לא מחר")
        self.assertFalse(d.reference)

    def test_queued_cancel_discards_inflight_call(self):
        entered, release = threading.Event(), threading.Event()
        def block(*a, **kw):
            entered.set()
            release.wait(3)
            return "late"
        model = Mock()
        model.transcribe.side_effect = block
        emit = Mock()
        w = AudioWorker(LiveDecoder(model, 16000), emit)
        w.submit([np.ones(9000)])
        self.assertTrue(entered.wait(2))
        w.cancel()
        release.set()
        w.thread.join(3)
        self.assertFalse(w.thread.is_alive())
        emit.assert_not_called()


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.guard, self.field = Guard(), Field("קיים")
        self.app = SimpleNamespace(config={"live_dictation": True, "bidi_isolate": False},
            recorder=Mock(), transcriber=Mock(), text_editor=Mock(), ui=Mock(), _clips_changed=Mock(),
            _dictation_notice=Mock(), _finish_transcription=Mock(), cancel_recording=Mock(),
            chatgpt=SimpleNamespace(enabled=False, generation=1, lock=threading.RLock(),
                                   data={"active": "test-only"}))
        self.app.recorder.take_live.return_value = ([], 16000)
        self.app.recorder.recording = True
        self.app._set_chatgpt_enabled = lambda flag: self.app.config.update(chatgpt_enabled=flag)
        self.history = self.enterContext(patch("live_session.history.add"))
        self.clips = self.enterContext(patch("live_session.clips.add_text"))
        self.enterContext(patch("live_session.corrections.apply", side_effect=lambda s:s))
        self.enterContext(patch("live_session.corrections.bias_terms", return_value=""))
        self.enterContext(patch("live_session.corrections.english_terms", return_value=[]))
        self.enterContext(patch("live_session.AudioWorker"))
        self.enterContext(patch("live_session.threading.Thread"))
        self.session = None

    def tearDown(self):
        if self.session and self.session.active:
            self.session.cancel()
        APP.processEvents()

    def enable(self, live=True):
        self.enterContext(patch("live_session.IS_MAC", False))
        self.app.chatgpt.enabled = True
        self.app.config.update(chatgpt_enabled=True, chatgpt_model="synthetic", chatgpt_live_rewrite=live,
                               live_rewrite_account=account_binding("test-only"))

    def start(self):
        self.session = self.app._live = LiveSession(self.app, self.guard, target=self.field)
        return self.session

    def test_stopped_session_shows_tail_while_only_final_result_can_be_saved_or_edited(self):
        self.enable(False)
        s = self.start()
        s._decoded(Segment(0, "מחר", True, 100))
        s.stop([], False)
        s._decoded(Segment(1, "בבוקר", False, 200))
        self.assertEqual(self.field.value.text, "קיים מחר בבוקר")
        self.history.assert_not_called()
        self.clips.assert_not_called()
        self.assertIsNone(s.ticket)
        s._decoded(Segment(1, "בבוקר", True, 200, True, "מחר בבוקר."))
        self.assertEqual(s.ticket.source, "מחר בבוקר.")
        s._edited(s.ticket, EditResult("מחר בבוקר.", "unchanged"))
        self.assertEqual(self.field.value.text, "קיים מחר בבוקר.")
        self.history.assert_called_once_with("מחר בבוקר.")
        self.clips.assert_called_once_with("מחר בבוקר.")

    def test_indicator_distinguishes_lost_field_from_completion(self):
        s = self.start()
        self.app.ui.feedback.assert_called_with("recording")
        s.draft.detach("ack_timeout")
        s._status()
        self.app.ui.feedback.assert_called_with("detached")
        s._decoded(Segment(0, "דני", True, 150, True))
        self.app.ui.feedback.assert_called_with("history")

    def test_indicator_never_reports_empty_or_failed_save_as_success(self):
        self.start()._save_result("")
        self.app.ui.feedback.assert_called_with("empty")
        self.history.return_value = False
        self.session._save_result("בדיקה")
        self.app.ui.feedback.assert_called_with("save_error")

    def test_guard_diagnostics_do_not_log_arbitrary_editor_errors(self):
        from live_field import TargetChanged
        s = self.start()
        with patch.object(self.field, "snapshot", side_effect=TargetChanged("private text")), \
                self.assertLogs("live", level="INFO") as records:
            s._decoded(Segment(0, "בוקר טוב", True, 100, True))
        self.assertIn("cause=field ", records.output[0])
        self.assertNotIn("private", str(records.output))
        self.assertNotIn("בוקר", str(records.output))

    def test_single_insert_waits_for_stop_keys_then_acks_once(self):
        self.field.insert_only = True
        s = self.start()
        s.stop([], False)
        with patch.object(self.field, "replace", side_effect=InputBusy):
            s._decoded(Segment(0, "בוקר טוב לכולם", True, 100, True))
            self.assertTrue(s.active)
            self.assertFalse(self.field.writes)
        s.tick()
        self.assertFalse(s.active)
        self.assertEqual(self.field.value.text, "קיים בוקר טוב לכולם")
        self.assertEqual(self.field.writes, 1)

    def test_insert_once_after_cloud_or_local_fallback(self):
        self.enable(False)
        for edited in (True, False):
            self.field = Field("קיים", insert_only=True)
            s = self.start()
            self.app.ui.feedback.assert_called_with("deferred")
            s._decoded(Segment(0, "בוקר", False, 50))
            s.stop([], False)
            s._decoded(Segment(0, "בוקר טוב לכולם", True, 100, True))
            self.assertEqual(self.field.writes, 0)
            s._edited(s.ticket, EditResult("בוקר טוב לכולם!", "edited") if edited else None)
            self.assertFalse(s.active)
            self.assertEqual(self.field.writes, 1)
            self.assertEqual(self.field.value.text, "קיים בוקר טוב לכולם" + ("!" if edited else ""))

    def test_insert_once_never_resumes_after_switch_or_edit(self):
        for change in ("focus", "manual", "cancel"):
            self.field, self.guard = Field("קיים", insert_only=True), Guard()
            s = self.start()
            s._decoded(Segment(0, "בוקר", False, 50))
            if change == "cancel":
                s.cancel()
            elif change == "focus":
                self.guard.ok = False
                s.tick()
                self.guard.ok = True
            else:
                self.field.move("ידני", 0)
            s._decoded(Segment(0, "בוקר טוב לכולם", True, 100, True))
            self.assertFalse(s.active)
            self.assertEqual(self.field.writes, 0)
            self.app.ui.copy_to_clipboard.assert_not_called()

    def test_no_cloud_or_intermediate_history(self):
        s = self.start()
        s._decoded(Segment(0, "דניאל", False, 100))
        self.history.assert_not_called()
        self.clips.assert_not_called()
        self.assertEqual(self.field.value.text, "קיים דניאל")
        s._decoded(Segment(0, "דני", True, 150, True))
        self.assertEqual(self.field.value.text, "קיים דני")
        self.history.assert_called_once_with("דני")
        self.clips.assert_called_once_with("דני")
        self.app.ui.feedback.assert_called_with("done")
        self.assertIsNone(s.ticket)

    def test_no_edit_target_copies_only_the_final_version(self):
        self.enterContext(patch("live_session.clipboard_generation", return_value=701))
        self.enterContext(patch("live_session.current_field", return_value=None))
        self.field = None
        s = self.start()
        s._decoded(Segment(0, "דניאל", False, 100))
        self.app.ui.copy_to_clipboard.assert_not_called()
        s._decoded(Segment(0, "דני", True, 150, True))
        self.app.ui.copy_to_clipboard.assert_called_once_with("דני")
        self.app.ui.feedback.assert_called_with("copied")

    def test_missing_target_preserves_intervening_user_copy(self):
        self.enterContext(patch("live_session.clipboard_generation", side_effect=[35, 36]))
        self.enterContext(patch("live_session.current_field", return_value=None))
        self.field = None
        self.start()._decoded(Segment(0, "שלום", True, 140, True))
        self.app.ui.copy_to_clipboard.assert_not_called()
        self.history.assert_called_once_with("שלום")

    def test_missing_target_does_not_copy_sensitive_or_cancelled_text(self):
        self.enterContext(patch("live_session.current_field", return_value=None))
        self.field = None
        self.start().cancel()
        self.start()._decoded(Segment(0, "sk-proj-" + "X"*32, True, 140, True))
        self.app.ui.copy_to_clipboard.assert_not_called()
        self.history.assert_not_called()

    def test_only_verified_remainder_is_copied(self):
        self.enterContext(patch("live_session.clipboard_generation", return_value=22))
        s = self.start()
        s._decoded(Segment(0, "דני", True, 150))
        self.guard.ok = False
        s._decoded(Segment(1, "מחר", True, 300, True))
        self.app.ui.copy_to_clipboard.assert_called_once_with("מחר")
        self.assertEqual(self.field.value.text, "קיים דני")

    def test_rewrite_does_not_clobber_next_sentence(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "שלום", False, 50))
        self.assertIsNone(s.ticket)
        s._decoded(Segment(0, "שלום דני", True, 100))
        t = s.ticket
        self.assertEqual(t.source, "שלום דני")
        s._decoded(Segment(1, "ניפגש", False, 150))
        s._edited(t, EditResult("היי דני.", "edited"))
        self.assertEqual(self.field.value.text, "קיים היי דני. ניפגש")
        s._decoded(Segment(1, "ניפגש מחר", True, 200, True))
        self.assertEqual(s.ticket.source, "ניפגש מחר")
        s._edited(s.ticket, EditResult("מחר.", "edited"))
        self.assertEqual(self.history.call_args.args[0], "היי דני. מחר.")
        self.assertIsNone(self.app._live)

    def test_only_a_natural_pause_or_stop_sends_closed_audio(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "קטע ראשון", True, 100, forced=True))
        self.assertIsNone(s.ticket)
        s._decoded(Segment(1, "המשך", True, 200))
        self.assertEqual(s.ticket.source, "קטע ראשון המשך")

    def test_duplicate_completion_and_disabled_history(self):
        self.enable()
        self.app.config["clipboard_history"] = False
        s = self.start()
        s._decoded(Segment(0, "בדיקה", True, 100, True))
        request = s.ticket
        s._edited(request, EditResult("בדיקה.", "edited"))
        s._edited(request, EditResult("שוב", "edited"))
        self.history.assert_called_once()
        self.clips.assert_not_called()
        self.assertEqual(self.field.value.text, "קיים בדיקה.")

    def test_mixed_logical_history_no_isolates(self):
        self.app.config["bidi_isolate"] = True
        text = "דָנִי ב־GitHub בשעה 12:30 👋"
        s = self.start()
        s._decoded(Segment(0, text, True, 100, True))
        self.history.assert_called_once_with(text)
        self.clips.assert_called_once_with(text)
        self.assertIn("\u2066", self.field.value.text)

    def test_quota_cancels_next_request(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "דני", True, 10))
        s._decoded(Segment(1, "שלום", True, 20))
        s._edited(s.ticket, EditResult("דני", "quota"))
        self.assertIsNone(s.ticket)
        self.assertIsNone(s.waiting)
        self.assertFalse(self.app.config["chatgpt_enabled"])
        s._decoded(Segment(2, "מחר", True, 30, True))
        self.history.assert_called_once_with("דני שלום מחר")

    def test_account_change_discards_delayed_request(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "דני", True, 10))
        request = s.ticket
        self.app.chatgpt.data["active"] = "other"
        self.app.chatgpt.generation += 1
        s._edited(request, EditResult("late", "edited"))
        self.assertFalse(s.permitted)
        self.assertEqual(self.field.value.text, "קיים דני")
        s.stop([], False)
        s._decoded(Segment(1, "המשך", True, 20, True))
        self.history.assert_called_once_with("דני המשך")

    def test_stop_key_still_down_retries_only_unsent_latest_value(self):
        s = self.start()
        with patch.object(self.field, "replace", side_effect=InputBusy):
            s._decoded(Segment(0, "בוקר", False, 10))
            self.assertIsNone(s.draft.inflight)
            until = s.draft.deadline
            s.stop([], False)
            s._decoded(Segment(0, "בוקר טוב", True, 20, True))
            self.assertEqual(until, s.draft.deadline)
            self.assertTrue(s.active)
        s.tick()
        self.assertEqual(self.field.value.text, "קיים בוקר טוב")
        self.assertEqual(self.field.writes, 1)
        self.assertFalse(s.active)

    def test_held_modifier_wait_has_a_deadline_and_checks_range(self):
        for move in (True, False):
            self.field = Field("קיים")
            s = self.start()
            with patch.object(self.field, "replace", side_effect=InputBusy):
                s.stop([], False)
                s._decoded(Segment(0, "מחר", True, 20, True))
            if move:
                self.field.move("עריכה", 0)
            else:
                s.draft.busy_until = 1
            s.tick()
            self.assertEqual(self.field.writes, 0)
            self.assertFalse(s.active)
            self.assertEqual(s.draft.reason, "range_changed" if move else "input_busy")

    def test_rewrite_waits_for_exact_readback_and_applies_once(self):
        self.enable(False)
        s = self.start()
        s.stop([], False)
        with patch.object(self.field, "replace", side_effect=TimeoutError) as send:
            s._decoded(Segment(0, "בוקר", True, 20, True))
            request = s.ticket
            s._edited(request, EditResult("בוקר טוב.", "edited"))
            s.tick()
            self.assertTrue(s.active)
            self.assertIsNotNone(s.pending_edit)
            send.assert_called_once()
        self.field.move("קיים בוקר", len("קיים בוקר"))
        s.tick()
        self.assertFalse(s.active)
        self.assertEqual(self.field.value.text, "קיים בוקר טוב.")
        self.assertEqual(self.field.writes, 1)
        self.history.assert_called_once()
        self.app.ui.set_overlay_state.assert_called_once_with("polishing")

    def test_ack_timeout_keeps_authorized_rewrite_in_history_only(self):
        self.enable(False)
        s = self.start()
        s._decoded(Segment(0, "אה", False, 10))
        with patch.object(self.field, "replace", side_effect=TimeoutError) as send:
            s._decoded(Segment(0, "A בדיקה", False, 20))
            s.draft.deadline = 1
            s.tick()
            self.assertEqual(s.draft.reason, "ack_timeout")
            s.stop([], False)
            s._decoded(Segment(0, "בדיקה אחת שתיים", True, 30, True))
            self.assertEqual(s.ticket.source, "בדיקה אחת שתיים")
            s._edited(s.ticket, EditResult("בדיקה אחת, שתיים.", "edited"))
            send.assert_called_once()
        self.assertEqual(self.field.value.text, "קיים אה")
        self.history.assert_called_once_with("בדיקה אחת, שתיים.", original_text="בדיקה אחת שתיים",
                                             edit_status="edited")
        self.app.ui.copy_to_clipboard.assert_not_called()
        self.app.ui.feedback.assert_called_with("edited_history")

    def test_ack_expiry_while_reply_waits_cannot_replay_or_rewrite_field(self):
        self.enable(False)
        s = self.start()
        s.stop([], False)
        with patch.object(self.field, "replace", side_effect=TimeoutError) as send:
            s._decoded(Segment(0, "בדיקה", True, 20, True))
            s._edited(s.ticket, EditResult("בדיקה.", "edited"))
            self.assertTrue(s.pending_edit)
            s.draft.deadline = 1
            s.tick()
            self.assertFalse(s.active)
            send.assert_called_once()
        self.history.assert_called_once_with("בדיקה.", original_text="בדיקה", edit_status="edited")
        self.app.ui.copy_to_clipboard.assert_not_called()

    def test_ack_expiry_does_not_authorize_cloud_or_allow_changed_targets(self):
        for use_cloud in (True, False):
            if use_cloud:
                self.enable(False)
            else:
                self.app.config["chatgpt_enabled"] = False
            self.guard = Guard()
            s = self.start()
            s.draft.detach("ack_timeout")
            if use_cloud:
                self.guard.ok = False
            s.stop([], False)
            s._decoded(Segment(0, "בדיקה", True, 20, True))
            self.assertIsNone(s.ticket)
            self.assertFalse(s.active)
        self.app.ui.copy_to_clipboard.assert_not_called()

    def test_lost_target_stops_waiting_for_cloud_immediately(self):
        self.enable(False)
        s = self.start()
        s.stop([], False)
        s._decoded(Segment(0, "שמור", True, 20, True))
        request = s.ticket
        self.guard.ok = False
        s.tick()
        self.assertFalse(s.active)
        self.assertTrue(request.cancelled.is_set())
        s._edited(request, EditResult("מאוחר", "edited"))
        self.history.assert_called_once_with("שמור")
        self.app.ui.feedback.assert_called_with("history")

    def test_final_timeout_shows_local_and_never_reopens_session(self):
        self.enable(False)
        s = self.start()
        s.stop([], False)
        with patch("live_session.time.monotonic", return_value=100):
            s._decoded(Segment(0, "בדיקה", True, 20, True))
            self.assertEqual(s.final_deadline, 108)
            request = s.ticket
            s._decoded(Segment(0, "כפול", True, 20, True))
        with patch("live_session.time.monotonic", return_value=109):
            s.tick()
        s._edited(request, EditResult("מאוחר", "edited"))
        self.assertEqual(self.field.writes, 1)
        self.app.ui.feedback.assert_called_with("local")
        self.history.assert_called_once_with("בדיקה")

    def test_retired_decoder_cannot_stop_or_write_into_next_session(self):
        for final in (None, Segment(0, "קודם מלא", True, 40, True)):
            self.guard = Guard()
            self.field = Field()
            old = self.start()
            old._decoded(Segment(0, "קודם", False, 10))
            old.stop([], False)
            self.assertTrue(old.start_next())
            self.assertFalse(self.guard.ok)
            self.guard = Guard()
            new = self.start()
            new._decoded(Segment(0, "חדש", False, 20))
            old._decoded(final)
            self.assertFalse(old.active)
            self.assertTrue(new.active)
            self.assertIsNone(self.app._finishing_live)
            self.assertIs(self.app._live, new)
            self.app.cancel_recording.assert_not_called()
            self.app._finish_transcription.assert_not_called()
            self.app.ui.copy_to_clipboard.assert_not_called()
            self.assertEqual(self.field.value.text, "קודם חדש")
            new.cancel()
        self.history.assert_called_once_with("קודם מלא")

    def test_one_total_wait_and_late_answer_is_ignored(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "בוקר טוב", True, 10))
        first = s.ticket
        s.stop([], False)
        s._decoded(Segment(1, "מחר", True, 20, True))
        s.final_deadline = 1
        s.tick()
        self.assertTrue(first.cancelled.is_set())
        s._edited(first, EditResult("מאוחר.", "edited"))
        self.history.assert_called_once_with("בוקר טוב מחר")
        self.assertEqual(self.field.value.text, "קיים בוקר טוב מחר")

    def test_early_writing_direction_applies_to_later_speech(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "תנסח הודעה לדני", True, 10))
        s._edited(s.ticket, EditResult("דני שלום,", "edited"))
        s._decoded(Segment(1, "ניפגש מחר", True, 20, True))
        self.assertEqual(s.ticket.source, "תנסח הודעה לדני ניפגש מחר")
        self.assertIsNone(s.waiting)

    def test_rewrite_with_secret_is_not_published(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "דני", True, 10))
        s._edited(s.ticket, EditResult("sk-proj-" + "X"*32, "edited"))
        self.assertEqual(self.field.value.text, "קיים")
        self.history.assert_not_called()
        self.clips.assert_not_called()

    def test_explicit_retroactive_instruction(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "מחר בארבע", True, 100))
        t = s.ticket
        s._decoded(Segment(1, "בעצם בחמש", True, 200, True))
        s._edited(t, EditResult("מחר בארבע.", "edited"))
        self.assertEqual(s.ticket.source, "מחר בארבע בעצם בחמש")
        s._edited(s.ticket, EditResult("מחר בחמש.", "edited"))
        self.assertEqual(self.field.value.text, "קיים מחר בחמש.")

    def test_no_retroactive_send_without_confirmation(self):
        s = self.start()
        s._decoded(Segment(0, "מקומי", True, 100))
        self.enable()
        s.sync_mode()
        self.assertTrue(s.confirming)
        self.assertIsNone(s.ticket)
        s.action("confirm")
        self.assertEqual(s.ticket.source, "מקומי")
        self.assertNotIn("קיים", s.ticket.source)

    def test_declined_transition(self):
        s = self.start()
        self.enable()
        s.sync_mode()
        s.action("decline")
        s._decoded(Segment(0, "מקומי", True, 150, True))
        self.assertIsNone(s.ticket)

    def test_final_only_cloud_and_manual_change(self):
        self.enable(False)
        s = self.start()
        s._decoded(Segment(0, "שלום", True, 100))
        self.assertIsNone(s.ticket)
        s._decoded(Segment(1, "מחר", True, 200, True))
        self.assertEqual(s.ticket.source, "שלום מחר")
        self.field.move("שינוי ידני", 10)
        s._edited(s.ticket, EditResult("תוצאה ישנה", "edited"))
        self.assertEqual(self.field.value.text, "שינוי ידני")

    def test_cancel_or_disabled_never_delivers_late_result(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "מחר", True, 100))
        t = s.ticket
        s.cancel()
        self.assertTrue(t.cancelled.is_set())
        s._edited(t, EditResult("אסור", "edited"))
        self.assertEqual(self.field.value.text, "קיים")
        self.history.assert_not_called()

    def test_suspect_then_innocuous(self):
        s = self.start()
        s._decoded(Segment(0, "הסיסמה שלי", False, 30))
        self.assertTrue(s.held)
        self.assertEqual(self.field.writes, 0)
        s._decoded(Segment(0, "הסיסמה שלי צריכה להיות חזקה", True, 100, True))
        self.history.assert_called_once()

    def test_synthetic_secret_split_across_updates(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "sk-proj-", False, 30))
        self.assertTrue(s.held)
        s._decoded(Segment(0, "sk-proj-" + "X"*32, True, 100, True))
        self.assertFalse(s.active)
        self.assertIsNone(s.ticket)
        self.assertEqual(self.field.writes, 0)
        self.history.assert_not_called()
        self.clips.assert_not_called()
        self.app._dictation_notice.assert_called_once()

    def test_secret_divided_by_pause_never_released(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "sk-proj-", True, 50))
        s._decoded(Segment(1, "X"*32, True, 150, True))
        self.assertFalse(s.active)
        self.assertIsNone(s.ticket)
        self.assertEqual(self.field.writes, 0)
        self.history.assert_not_called()

    def test_consent_does_not_move_to_another_account(self):
        self.enable()
        self.assertFalse(live_consent(self.app.config, "different"))
        self.assertEqual(screen("הסיסמה שלי היא"), "hold")
        self.assertEqual(screen("הסיסמה שלי היא 123456"), "block")
        self.assertEqual(screen("הסיסמה שלי היא", final=True), "block")

    def test_manual_change_during_rewrite_then_continue(self):
        self.enable()
        s = self.start()
        s._decoded(Segment(0, "דניאל", True, 10))
        first = s.ticket
        self.field.move("קיים דני", 8)
        s._edited(first, EditResult("דניאל.", "edited"))
        s._decoded(Segment(1, "מחר", True, 20))
        self.assertEqual(self.field.value.text, "קיים דני מחר")
        self.assertEqual(s.ticket.source, "מחר")
        s._edited(s.ticket, EditResult("מחר.", "edited"))
        self.assertEqual(self.field.value.text, "קיים דני מחר.")

    def test_fullscreen_saved_only(self):
        s = self.start()
        s.stop([], True)
        s._decoded(Segment(0, "ברקע", True, 100, True))
        self.history.assert_called_once_with("ברקע")
        self.assertEqual(self.field.writes, 0)


    def test_transient_read_recovers_both_composers_including_final(self):
        for seed in ("", "קיים"):
            self.field = Field(seed)
            session = self.start()
            session._decoded(Segment(0, "מחר", False, 10))
            with patch.object(self.field, "snapshot", side_effect=TimeoutError):
                session._decoded(Segment(0, "ביום רביעי", True, 20, True))
            self.assertTrue(session.active)
            self.assertTrue(session.draft.paused)
            session.tick()
            self.assertEqual(self.field.value.text, (seed+" ביום רביעי").strip())
            self.assertEqual(session.draft.updates, 2)
            self.assertFalse(session.active)
            self.assertFalse(session.draft.detached)
            self.app.ui.copy_to_clipboard.assert_not_called()

    def test_timeout_does_not_duplicate_or_guess(self):
        session = self.start()
        session._decoded(Segment(0, "שלום", False, 10))
        self.field.replace = Mock(side_effect=TimeoutError)
        session._decoded(Segment(0, "שלום עולם", False, 15))
        session._decoded(Segment(0, "שלום עולם שוב", True, 20, True))
        session.draft.deadline = 1
        session.tick()
        self.assertTrue(session.draft.uncertain)
        self.assertFalse(session.draft.pending)
        self.field.replace.assert_called_once()
        self.history.assert_called_once_with("שלום עולם שוב")
        self.app.ui.copy_to_clipboard.assert_not_called()

    def test_short_reconciliation_does_not_erase_second_sentence(self):
        s = self.start()
        s._decoded(Segment(0, "מחר", True, 300))
        s._decoded(Segment(1, "נפגש ליד תחנת הרכבת", True, 500, True, "מחר."))
        self.assertEqual(self.field.value.text, "קיים מחר נפגש ליד תחנת הרכבת")
        self.history.assert_called_once_with("מחר נפגש ליד תחנת הרכבת")

    def test_truncated_cloud_prefix_does_not_erase_local_words(self):
        self.enable(live=False)
        s = self.start()
        text = "מחר נפגש ליד תחנת הרכבת"
        s._decoded(Segment(0, text, True, 500, True))
        s._edited(s.ticket, EditResult("מחר.", "edited"))
        self.assertEqual(self.field.value.text, "קיים " + text)
        self.history.assert_called_once_with(text)

    def test_partial_ack_after_stop(self):
        session = self.start()
        self.field.replace = Mock(side_effect=TimeoutError)
        session._decoded(Segment(0, "שלום", False, 10))
        session._decoded(Segment(0, "שלום עולם", True, 20, True))
        self.field.replace.assert_called_once()
        self.field.move("קיים שלום", len("קיים שלום"))
        del self.field.replace
        session.tick()
        self.assertEqual(self.field.value.text, "קיים שלום עולם")
        self.assertEqual(session.draft.updates, 2)
        self.history.assert_called_once_with("שלום עולם")

    def test_selection_pauses_and_previous_audio_never_replayed(self):
        session = self.start()
        session._decoded(Segment(0, "התחלה", False, 10))
        session.samples = 20
        old = self.field.value.text
        self.field.value = Snapshot(old, 0, 3)
        session._decoded(Segment(0, "התחלה כאן", False, 15))
        self.assertEqual(self.field.value, Snapshot(old, 0, 3))
        self.field.move(old, 0)
        session.tick()
        session._decoded(Segment(0, "התחלה כאן", True, 20, forced=True))
        session._decoded(Segment(1, "חדש", True, 40, True))
        self.assertEqual(self.field.value.text, "חדש קיים התחלה")
        self.history.assert_called_once_with("התחלה כאן חדש")

    def test_changed_prefix_after_switch_is_never_a_remainder(self):
        session = self.start()
        session._decoded(Segment(0, "ביום שלישי", False, 10))
        self.guard.ok = False
        session._decoded(Segment(0, "ברביעי בבוקר", True, 20, True))
        self.assertEqual(self.field.value.text, "קיים ביום שלישי")
        self.assertTrue(session.draft.uncertain)
        self.assertEqual(session.draft.pending, "")
        self.app.ui.copy_to_clipboard.assert_not_called()
        self.history.assert_called_once_with("ברביעי בבוקר")

    def test_no_partial_clipboard_after_user_copy(self):
        self.enterContext(patch("live_session.clipboard_generation", side_effect=[12, 13]))
        session = self.start()
        session._decoded(Segment(0, "אחת", True, 10))
        self.guard.ok = False
        session._decoded(Segment(1, "שתיים", True, 20, True))
        self.app.ui.copy_to_clipboard.assert_not_called()

    def test_profile_locked_and_no_context_or_silent_consent(self):
        self.field.profile = "mail"
        session = self.start()
        self.field.profile = "chat"
        session._decoded(Segment(0, "כתוב הודעה קצרה", True, 10))
        self.enable()
        session.sync_mode()
        self.assertIsNone(session.ticket)
        self.assertTrue(session.confirming)
        self.app.ui.live_confirmation.call_args.args[0]("confirm")
        self.assertEqual(session.ticket.profile, "mail")
        self.assertEqual(session.ticket.source, "כתוב הודעה קצרה")
        self.app.config["chatgpt_live_rewrite"] = False
        session._edited(session.ticket, EditResult("מאוחר", "edited"))
        self.assertEqual(self.field.value.text, "קיים כתוב הודעה קצרה")

    def test_lost_literals_or_negation_keep_the_local_draft(self):
        self.enable()
        source = "אל תשנה את config.py ואת API בגרסה 1.2"
        for bad in (source[3:], source.replace("1.2", "1.3"), source.replace("config.py", "app.py")):
            self.field = Field()
            session = self.start()
            session._decoded(Segment(0, source, True, 10, True))
            session._edited(session.ticket, EditResult(bad, "edited"))
            self.assertEqual(self.field.value.text, source)

    def test_mac_keeps_cloud_off_even_with_synthetic_account(self):
        self.enable()
        with patch("live_session.IS_MAC", True):
            session = self.start()
            session._decoded(Segment(0, "מקומי", True, 10, True))
            self.assertIsNone(session.ticket)
            self.assertFalse(session.permitted)

    def test_no_windows_through_all_states_and_consent_in_main(self):
        from ui import AppUI
        from config import DEFAULTS
        ui = AppUI(dict(DEFAULTS), Mock(), Mock(), Mock(return_value=[]), Mock(), Mock(), Mock())
        self.addCleanup(ui._overlay.deleteLater)
        ui.copy_to_clipboard = Mock(return_value=True)
        self.app.ui = ui
        before = {w for w in APP.topLevelWidgets() if w.isVisible()}
        session = self.start()
        for state in ("recording", "transcribing", "polishing", "idle"):
            ui.set_overlay_state(state)
            APP.processEvents()
            self.assertFalse(ui._overlay.isVisible())
        session._decoded(Segment(0, "מקומי", True, 10))
        self.enable()
        session.sync_mode()
        self.assertIsNotNone(ui._live_action)
        self.guard.ok = False
        session._decoded(Segment(1, "מקומי", True, 20, True))
        APP.processEvents()
        self.assertIsNone(ui._live_action)
        self.assertFalse({w for w in APP.topLevelWidgets() if w.isVisible()} - before)
