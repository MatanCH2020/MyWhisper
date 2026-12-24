"""The removed Ollama settings cannot change the local dictation path."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import ANY, Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from PySide6.QtCore import QObject
import config
import main


class DictationPipelineTest(unittest.TestCase):
    def test_old_ollama_config_is_ignored_and_learned_text_is_pasted(self):
        app = main.Mywishper.__new__(main.Mywishper)
        QObject.__init__(app)
        app.transcriber = Mock()
        app.transcriber.transcribe.return_value = "תמלול מקומי"
        app.config = {"llm_polish": True, "llm_compare": True, "llm_model": "obsolete",
                      "bidi_isolate": False, "restore_clipboard": False}
        app.ui, app.tray = Mock(), Mock()
        app.clipwatch = None
        with patch.object(main.corrections, "bias_terms", return_value=""), \
             patch.object(main.corrections, "english_terms", return_value=[]), \
             patch.object(main.corrections, "apply", return_value="טקסט מתוקן") as correct, \
             patch.object(main.clips, "add_text", return_value={}), \
             patch.object(main.history, "add") as history, \
             patch.object(main, "foreground_is_fullscreen", return_value=False), \
             patch.object(main, "same_destination", return_value=True), \
             patch.object(main, "paste_text") as paste:
            app._worker([0])
        correct.assert_called_once_with("תמלול מקומי")
        history.assert_called_once_with("טקסט מתוקן")
        paste.assert_called_once_with("טקסט מתוקן", False, 0.5, destination_check=ANY)


    def test_only_known_automatic_paste_stops_chime(self):
        for allowed, result, fullscreen, calls, chimes in (
            (False, True, False, 0, 1),
            (True, main.CLIPBOARD_CHANGED, False, 1, 1),
            (True, False, False, 1, 1),
            (True, True, False, 1, 0),
            (True, None, False, 1, 0),
            (True, True, True, 0, 0),
        ):
            with self.subTest(allowed=allowed, result=result, fullscreen=fullscreen):
                app = main.Mywishper.__new__(main.Mywishper)
                QObject.__init__(app)
                app.transcriber = Mock()
                app.transcriber.transcribe.return_value = "Test transcript"
                app.config = {"bidi_isolate": False, "clipboard_history": False}
                app.ui, app.tray = Mock(), Mock()
                app.clipwatch = None
                with patch.object(main.corrections, "bias_terms", return_value=""), \
                     patch.object(main.corrections, "english_terms", return_value=[]), \
                     patch.object(main.corrections, "apply", return_value="Test transcript"), \
                     patch.object(main.history, "add") as history, \
                     patch.object(main, "foreground_is_fullscreen", return_value=fullscreen), \
                     patch.object(main, "same_destination", return_value=allowed), \
                     patch.object(main, "paste_text", return_value=result) as paste, \
                     patch.object(main.sounds, "paste_withheld") as cue, \
                     patch.object(main.log, "info") as log:
                    app._worker([0])
                history.assert_called_once_with("Test transcript")
                self.assertEqual(paste.call_count, calls)
                self.assertEqual(cue.call_count, chimes)
                if not calls or result is False or result is main.CLIPBOARD_CHANGED:
                    cause = ("destination_before_write" if not calls else
                             "clipboard_changed" if result is main.CLIPBOARD_CHANGED else
                             "destination_before_paste")
                    log.assert_any_call("Automatic paste withheld; history saved: %s; cause=%s",
                                        False, cause)
                if calls and result is True:
                    log.assert_any_call(
                        "Paste shortcut attempted (%d characters); app receipt unverified", 15
                    )

    def test_paste_withheld_tone_honors_mute_and_volume(self):
        with patch.object(main.sounds, "_enabled", False), \
             patch.object(main.sounds.sd, "play") as play:
            main.sounds.paste_withheld()
            play.assert_not_called()
        with patch.object(main.sounds, "_enabled", True), \
             patch.object(main.sounds, "_volume", 0.25), \
             patch.object(main.sounds.sd, "play") as play:
            main.sounds.paste_withheld()
            audio, rate = play.call_args.args
            self.assertEqual(rate, 44100)
            self.assertLess(float(abs(audio).max()), 0.081)

    def test_retired_config_keys_are_removed_but_future_keys_survive(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(config, "CONFIG_PATH", Path(folder) / "config.json"):
            config.save_config({"llm_polish": True, "llm_model": "old", "future": 123})
            loaded = config.load_config()
        self.assertNotIn("llm_polish", loaded)
        self.assertNotIn("llm_model", loaded)
        self.assertEqual(loaded["future"], 123)
