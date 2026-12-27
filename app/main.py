"""Mywishper — global Hebrew dictation for Windows.

Press the global hotkey once to start recording, again to stop. The speech is
transcribed locally. Live dictation targets a verified editor without a floating
preview. The optional classic mode uses one guarded paste at the end.
"""
import ctypes
import enum
from platform_support import IS_MAC
if not IS_MAC:
    import updater
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path

# Allow running as `python app/main.py` from the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent))

if __name__ == "__main__" and "--verify-bundle" in sys.argv:
    from macos_bundle_check import verify
    verify()
    sys.exit(0)

# Qt manages per-monitor DPI awareness itself, so no manual ctypes DPI call.

# Single-instance guard: a named Windows mutex. CreateMutexW succeeds in every
# process, but only the first one creates it fresh; any later process gets
# ERROR_ALREADY_EXISTS and bails out. This is more reliable than a socket bind
# and is checked *before* the heavy ML imports so a duplicate launch exits
# instantly instead of loading the model and flashing a second tray icon.
_MUTEX_NAME = "MyWhisper_MatanDigital_SingleInstance_v1"
_instance_mutex = None  # kept alive for the process lifetime (OS frees on exit)


def _acquire_single_instance():
    global _instance_mutex
    if IS_MAC:
        from macos_system import acquire_single_instance
        return acquire_single_instance()
    try:
        kernel32 = ctypes.windll.kernel32
        _instance_mutex = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
        ERROR_ALREADY_EXISTS = 183
        return kernel32.GetLastError() != ERROR_ALREADY_EXISTS
    except Exception:
        return True  # never block startup if the guard itself errors


if __name__ == "__main__" and not _acquire_single_instance():
    print("[mywishper] Another instance is already running. Exiting.")
    sys.exit(0)

import applog
if __name__ == "__main__":
    applog.setup()

import logging
log = logging.getLogger("main")

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtGui import QIcon, QImage
from PySide6.QtWidgets import QApplication

import clips
import corrections
import history
import sounds
import safe_json
import theme
from config import load_config, save_config
from delivery import CLIPBOARD_CHANGED
from live_session import LiveSession, clipboard_generation, clipped_edit
from live_field import SecureInput
from live_privacy import screen
from recorder import Recorder, has_input_device, list_input_devices, MicMonitor, MicrophoneUnavailable
if IS_MAC:
    from mlx_transcriber import Transcriber
    from macos_system import foreground_is_fullscreen, foreground_window, same_destination, DestinationGuard
    from macos_hotkey import HotkeyManager, TempHotkey
    from macos_clipboard import paste_text
else:
    from transcriber import Transcriber
    from fullscreen import foreground_is_fullscreen
    from hotkey import HotkeyManager, TempHotkey
    from paste import paste_text
    from delivery import foreground_window, same_destination, DestinationGuard
from ui import AppUI
from tray import Tray
if not IS_MAC:
    from cloud_http import CloudHTTP
    from chatgpt_auth import ChatGPTAuth, AuthError, initial_model
    from history_scanner import HistoryScanner
    from text_editor import TextEditor
    from external_browser import browser_choices, open_external_browser



class State(enum.Enum):
    """Explicit states for the toggle-based dictation state machine."""
    IDLE = "idle"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"


class Mywishper(QObject):
    _worker_finished = Signal()
    _clips_changed = Signal()
    _load_finished = Signal(bool)
    _storage_error = Signal(str)
    _update_prepared = Signal(str, str)
    _update_stage = Signal(str, int)

    def __init__(self, startup=False):
        super().__init__()
        self._startup = startup
        self._hotkey_ready = False
        self._closing = False
        self._updating = False
        self._update_prepared.connect(self._launch_update)
        self._worker_finished.connect(self._finish_transcription)
        self._clips_changed.connect(self._refresh_clips)
        self._load_finished.connect(self._finish_load)
        self._storage_error.connect(self._show_storage_error)
        self.config = load_config()
        self._cloud_timer = None
        if not IS_MAC:
            self.cloud_http = CloudHTTP()
            self.chatgpt = ChatGPTAuth(self.cloud_http)
            self.text_editor = TextEditor(self.chatgpt, self.cloud_http)
            self.history_scanner = HistoryScanner(self.chatgpt, self.cloud_http)
            self._set_chatgpt_enabled(self.config.get("chatgpt_enabled") is True)
            self._cloud_timer = QTimer(self)
            self._cloud_timer.timeout.connect(self.chatgpt.schedule_refresh)
            self._cloud_timer.start(30000)
            self.chatgpt.schedule_refresh()
        self._apply_sound_config()

        self.recorder = Recorder(self.config.get("input_device") or None)
        # The transcriber object exists immediately, but its model is loaded in
        # the background by start() (on first run it's a ~2GB download) and may
        # be released later to free the GPU/CPU when idle or a game is running.
        self.transcriber = Transcriber(self.config)
        self.ui = AppUI(
            self.config,
            level_provider=self.recorder.get_level,
            on_change=self._on_settings_change,
            get_history=history.load,
            clear_history=history.clear,
            test_sound=sounds.play,
            import_sound=sounds.import_sound,
            flag_tokens=corrections.flag_tokens,
            add_correction=corrections.add_correction,
            approve_word=corrections.approve_word,
            list_corrections=corrections.list_corrections,
            remove_correction=corrections.remove_correction,
            apply_corrections=corrections.apply,
            format_bidi=corrections.format_bidi,
            update_history=history.update,
            delete_history=history.delete,
            restore_history=history.restore,
            suggest_similar=corrections.suggest_similar,
            english_terms=corrections.english_terms,
            add_english_term=corrections.add_english_term,
            remove_english_term=corrections.remove_english_term,
        )
        self.tray = Tray(
            on_quit=self.quit,
            on_settings=self.ui.open_settings,
            hotkey=self.config.get("hotkey"),
            palette=self.ui.p,
            on_clips=lambda: self.show_clips(toggle=False),
        )
        self.ui.notify = self.tray.notify  # balloon hints (minimize-to-tray etc.)
        safe_json.set_error_handler(self._storage_error.emit)
        self.hotkeys = HotkeyManager(self.config.get("hotkey"), self.toggle)
        # Clipboard history: a watcher on the Qt clipboard plus its own hotkey.
        self.clipwatch = None
        self.clip_hotkeys = None
        self._clip_picker = None
        if self.config.get("clipboard_history", True):
            from clipwatch import ClipboardWatcher
            if not self.config.get("unified_history_imported", False):
                if clips.import_transcriptions(history.load()):
                    self.config["unified_history_imported"] = True
                    save_config(self.config)
            self.clipwatch = ClipboardWatcher(on_change=self._clips_changed.emit)
            self.clipwatch.set_paused(bool(self.config.get("clipboard_paused")))
            self.clip_hotkeys = HotkeyManager(
                self.config.get("clipboard_hotkey", "ctrl+`"), self.show_clips)
        self.ui.clip_paused = lambda: bool(self.clipwatch and self.clipwatch.is_paused())
        self.ui.set_clip_paused = self._set_clip_paused
        self.ui.clear_clips = self._clear_clips
        self._live = None
        self._finishing_live = None
        self.ui.clip_count = clips.count
        self.ui.open_clips = lambda: self.show_clips(toggle=False)
        self.ui.copy_to_clipboard = lambda text: self._use_clip({"kind": "text", "text": text})
        self.ui.set_hotkey = self._set_hotkey            # live hotkey editor
        self.ui.list_input_devices = lambda: [n for _, n in list_input_devices()]
        self.ui.set_input_device = self._set_input_device
        self.mic_monitor = MicMonitor()          # live level meter for the mic test
        self.ui.mic_test_start = self._mic_test_start
        self.ui.mic_test_stop = self.mic_monitor.stop
        self.ui.mic_level = self.mic_monitor.level
        self.ui.model_status = self._model_status
        import support
        self.ui.support_diagnostics = lambda: support.diagnostics(self.config, self.transcriber)
        self.ui.submit_support_report = support.submit_report
        self.ui.check_update = self._check_update
        self.ui.do_update = self._do_update
        self._update_stage.connect(self.ui.show_update_stage)
        self.ui.open_mac_setup = self.open_mac_setup
        self.ui.set_clip_hotkey = self._set_clip_hotkey
        if not IS_MAC:
            self.ui.chatgpt_status = self._chatgpt_status
            self.ui.chatgpt_action = self._chatgpt_action
            self.ui.chatgpt_browsers = browser_choices
            self.ui.scan_history = self._scan_history
            self.ui.cancel_history_scan = self.history_scanner.cancel
            self.ui.undo_history_scan = self.history_scanner.undo
            self.ui.can_undo_history_scan = self.history_scanner.can_undo
            self.ui.history_scan_report = self.history_scanner.report
            self.ui.prepare_history_scan = self.history_scanner.prepare

        # A protected field can abort capture synchronously inside toggle().
        self._lock = threading.RLock()
        self._state = State.IDLE
        self._esc_hook = None   # Esc-to-cancel, registered only while recording
        self._max_timer = None  # auto-stop for a forgotten recording
        self._load_error = False
        self._loading = False           # model load in progress
        self._fullscreen_paused = False
        self._model_ever_ready = False  # first successful load happened
        self._last_used = time.monotonic()
        self._resource_timer = None     # idle / fullscreen release poll

    def open_mac_setup(self):
        if not IS_MAC:
            return
        from macos_setup import MacSetup
        if not hasattr(self, "_mac_setup"):
            self._mac_setup = MacSetup(self.transcriber.download, self._start_load_async)
        self._mac_setup.show()
        self._mac_setup.raise_()
        self._mac_setup.activateWindow()

    def _set_clip_hotkey(self, combo):
        if self.clip_hotkeys is None:
            return False
        previous = self.config.get("clipboard_hotkey")
        try:
            self.clip_hotkeys.rebind(combo)
        except (ValueError, OSError):
            return False
        self.config["clipboard_hotkey"] = combo
        if not save_config(self.config):
            self.config["clipboard_hotkey"] = previous
            self.clip_hotkeys.rebind(previous)
            return False
        return True

    def _apply_sound_config(self):
        sounds.configure(
            enabled=self.config.get("sounds", True),
            volume=self.config.get("sound_volume", 0.25),
        )

    def _chatgpt_status(self):
        status = self.chatgpt.status()
        status["model"] = self.config.get("chatgpt_model", "")
        status["probe"] = getattr(self, "_cloud_probe", "")
        return status

    def _set_chatgpt_enabled(self, enabled):
        status = self.chatgpt.status()
        allowed = (status["connected"] and status["eligible"] and not status["error"]
                   and self.config.get("chatgpt_model") in {m["slug"] for m in status["models"]})
        enabled = enabled is True and bool(allowed)
        self.chatgpt.set_enabled(enabled)
        self.text_editor.cancel()
        if hasattr(self, "history_scanner"):
            self.history_scanner.cancel()
        self.config["chatgpt_enabled"] = enabled
        if not save_config(self.config):
            self.chatgpt.set_enabled(False)
            self.config["chatgpt_enabled"] = False
            enabled = False
        if enabled:
            self.chatgpt.schedule_refresh()
        return enabled

    def _scan_history(self, progress, ticket=None):
        result = self.history_scanner.scan(self.config.get("chatgpt_model", ""), detail=progress, ticket=ticket)
        if result.status in ("quota", "authorization", "ineligible"):
            self.chatgpt.error = result.status
            self._set_chatgpt_enabled(False)
        log.info("History scan status=%s scanned=%d corrected=%d learned=%d english=%d",
                 result.status, result.scanned, result.corrected, result.learned, result.english)
        return asdict(result)

    def _chatgpt_action(self, action, value=None):
        """Injected callback. Network actions are invoked on a UI worker thread."""
        message = ""
        try:
            if action == "enable":
                if value is True and self.chatgpt.error in ("quota", "unsupported"):
                    self.chatgpt.error = ""
                if not self._set_chatgpt_enabled(value) and value is True:
                    message = "העריכה כבויה. יש לחבר חשבון זכאי ולבחור מודל זמין."
            elif action == "model":
                was_enabled = self.chatgpt.enabled
                self._set_chatgpt_enabled(False)
                if value in {m["slug"] for m in self.chatgpt.status()["models"]}:
                    self.config["chatgpt_model"] = value
                    save_config(self.config)
                    self._cloud_probe = ""
                    if was_enabled:
                        self._set_chatgpt_enabled(True)
            elif action in ("login", "relogin", "select", "disconnect"):
                self._cloud_probe = ""
                self._set_chatgpt_enabled(False)
                if action in ("login", "relogin"):
                    self.chatgpt.sign_in(returning=action == "relogin", browser=lambda url:
                        open_external_browser(url, self.config.get("chatgpt_browser", "system")))
                    message = ("החשבון מחובר. השימוש במסגרת חשבון ChatGPT ובכפוף למכסתו. "
                               "העריכה עדיין כבויה; אפשר להפעיל אותה בנפרד.")
                    if not self.chatgpt.status()["eligible"]:
                        message = "החשבון מחובר, אך לא אושר שימוש במסגרת ChatGPT או שאינו זכאי. התמלול ממשיך מקומית."
                elif action == "select":
                    self.chatgpt.select(value)
                    if self.chatgpt.status()["connected"]:
                        self.chatgpt.catalog()
                else:
                    if not self.chatgpt.disconnect():
                        message = ("נותקת במחשב. ביטול ההרשאה בשרת לא אושר; "
                                   "אפשר לנתק את MyWhisper בהגדרות ChatGPT.")
                status = self.chatgpt.status()
                if action == "disconnect" or not status.get("catalog_error"):
                    self.config["chatgpt_model"] = initial_model(self.config.get("chatgpt_model", ""), status["models"])
                    save_config(self.config)
            elif action == "welcome":
                with self.chatgpt.lock:
                    self.chatgpt.data["welcome_seen"] = True
                    self.chatgpt.store.save(self.chatgpt.data)
            elif action == "browser":
                if value in {b["slug"] for b in browser_choices()}:
                    self.config["chatgpt_browser"] = value
                    save_config(self.config)
            elif action == "usage":
                if not open_external_browser("https://chatgpt.com/settings/usage", self.config.get("chatgpt_browser", "system")):
                    message = "לא ניתן לפתוח דפדפן חיצוני. בחר דפדפן מותקן בהגדרות ההתחברות."
            elif action == "catalog":
                self.chatgpt.catalog()
                models = self.chatgpt.status()["models"]
                previous = self.config.get("chatgpt_model", "")
                if previous not in {m["slug"] for m in models}:
                    self._set_chatgpt_enabled(False)
                    self.config["chatgpt_model"] = "" if previous else initial_model("", models)
                    save_config(self.config)
            elif action == "probe":
                if not self.chatgpt.enabled:
                    message = "בחר AI בענן כדי לאפשר בדיקה עם טקסט דוגמה."
                else:
                    generation = self.chatgpt.generation
                    model = self.config.get("chatgpt_model", "")
                    self.chatgpt.catalog()
                    result = self.text_editor.edit("נסח הודעה קצרה: הפגישה ביום ראשון בשעה 10:30.",
                                                   model, generation=generation)
                    if generation == self.chatgpt.generation:
                        message = (f"בדיקת עיבוד הצליחה · {model} · {result.elapsed_ms / 1000:.1f} שניות"
                                   if result.status in ("edited", "unchanged") else
                                   "בדיקת העיבוד לא הושלמה: " + {
                                       "timeout": "תם זמן ההמתנה למודל",
                                       "connection": "לא התקבלה תשובה תקינה מהשירות",
                                       "quota": "מכסת החשבון אינה זמינה",
                                       "authorization": "נדרשת התחברות מחדש",
                                       "ineligible": "החשבון אינו זכאי",
                                       "unsupported": "המודל אינו זמין לעיבוד זה",
                                   }.get(result.status, "התשובה לא הושלמה או בוטלה"))
                        self._cloud_probe = message
                        if result.status in ("quota", "ineligible", "authorization", "unsupported"):
                            self.chatgpt.error = result.status
                            self._set_chatgpt_enabled(False)
            elif action == "cancel":
                self.chatgpt._signin_cancel.set()
        except AuthError as error:
            log.info("ChatGPT action %s did not complete (%s)", action, str(error))
            message = {
                "permission": "החשבון לא אישר שימוש במסגרת ChatGPT או אינו זכאי. התמלול ממשיך מקומית.",
                "identity": "אימות זהות החשבון נכשל. יש להתחבר מחדש.",
                "authorization": "ההרשאה פגה או נדחתה. יש להתחבר מחדש.",
                "session_expired": "החשבון שמור. להפעלת חידוש ההרשאה בחר AI בענן, או לחץ חדש התחברות.",
                "storage": "לא ניתן לקרוא או לשמור את ההרשאות המוצפנות. העריכה נשארת כבויה.",
                "timeout": "ההתחברות לא הושלמה בזמן. אפשר לנסות שוב.",
                "cancelled": "ההתחברות בוטלה.",
                "browser": "לא ניתן לפתוח את הדפדפן להתחברות.",
            }.get(str(error), "החיבור לא הושלם. אפשר לנסות שוב; התמלול ממשיך מקומית.")
        except Exception:
            log.info("ChatGPT action %s did not complete", action)
            message = "החיבור לא הושלם. בדוק את האינטרנט ונסה שוב; התמלול ממשיך מקומית."
        if (action in ("enable", "model") and getattr(self, "_state", None) == State.RECORDING
                and not getattr(self, "_live", None)):
            self._classic_consent()
        status = self._chatgpt_status()
        return {**status, "message": message,
                "needs_welcome": status["eligible"] and not self.chatgpt.data.get("welcome_seen", False)}

    def _on_settings_change(self, config):
        """Apply settings without changing the mode of captured audio."""
        self.config = config
        if IS_MAC:
            self.config["chatgpt_enabled"] = False
        if getattr(self, "_live", None):
            self._live.sync_mode()
        self._apply_sound_config()
        palette = theme.palette(self.config.get("theme", "dark"))
        self.tray.set_palette(palette)
        if self._clip_picker is not None:
            self._clip_picker.set_palette(palette)
        return save_config(self.config)

    @Slot(str)
    def _show_storage_error(self, message):
        if not self._closing:
            self.tray.notify("MyWhisper — שמירת נתונים", message, "warning")

    def _set_hotkey(self, new_hotkey):
        """Live-rebind the global hotkey from the settings UI. Returns True on
        success, False if the combo is invalid / rejected by the OS."""
        new_hotkey = (new_hotkey or "").strip().lower()
        if not new_hotkey:
            return False
        if new_hotkey == self.config.get("hotkey"):
            return True
        previous = self.config.get("hotkey")
        try:
            self.hotkeys.rebind(new_hotkey)
        except Exception:
            log.exception("Failed to set hotkey '%s'", new_hotkey)
            return False
        self.config["hotkey"] = new_hotkey
        if not save_config(self.config):
            self.config["hotkey"] = previous
            try:
                self.hotkeys.rebind(previous)
            except Exception:
                log.exception("Could not restore the previous hotkey binding")
            return False
        self.tray.set_hotkey_label(new_hotkey)
        self._hotkey_ready = not getattr(self, "_fullscreen_paused", False)
        log.info("Hotkey changed to '%s'.", new_hotkey)
        return True

    def _set_input_device(self, name):
        """Change the microphone used for recording (from the settings UI)."""
        self.recorder.set_device(name or None)
        self.config["input_device"] = name or ""
        save_config(self.config)
        log.info("Input device set to %r.", name or "system default")

    def _mic_test_start(self, name):
        """Open the given mic for the live level meter. False if it won't open."""
        try:
            self.mic_monitor.start(name or None)
            return True
        except Exception:
            log.exception("Mic test failed to open device %r", name)
            return False

    # ---- clipboard history ----
    @Slot()
    def _refresh_clips(self):
        picker = getattr(self, "_clip_picker", None)
        if picker is not None and picker.isVisible():
            picker.refresh_entries(clips.load())

    def _clear_clips(self):
        result = self.clipwatch.clear_history() if self.clipwatch else clips.clear()
        if self._clip_picker is not None:
            self._clip_picker._undo = None
            self._clip_picker._undo_btn.hide()
            self._clip_picker.refresh_entries(clips.load())
        return result

    def _clipboard_allowed(self):
        if IS_MAC:
            from macos_clipboard import clipboard_allowed
            return clipboard_allowed()
        return True

    def show_clips(self, toggle=True):
        """Open the clip picker (clipboard hotkey). Built on first use."""
        if self._clip_picker is None:
            from clipui import ClipPicker
            self._clip_picker = ClipPicker(
                self.ui.p, on_pick=self._use_clip,
                on_delete=lambda cid: clips.delete(cid),
                on_clear=self.ui.clear_clips, on_theme=self.ui.toggle_theme,
                on_restore=clips.restore, on_pin=clips.set_pinned,
                is_paused=self.ui.clip_paused, on_pause=self._set_clip_paused,
                capture_enabled=self.config.get("clipboard_history", True),
                capture_allowed=self._clipboard_allowed)
        if toggle and self._clip_picker.is_foreground():
            self._clip_picker.hide()   # same key closes it again
            return
        self._clip_picker.show_for(clips.load(), preserve=self._clip_picker.isVisible())

    def _use_clip(self, entry):
        """Put a chosen clip back on the clipboard for the user to paste."""
        cb = QApplication.clipboard()
        def write(action):
            if self.clipwatch:
                self.clipwatch.write_qt(action)
            else:
                action()
        try:
            if entry.get("kind") == "image":
                img = QImage(entry.get("path", ""))
                if img.isNull():
                    log.warning("Clip image missing: %s", entry.get("path"))
                    return False
                write(lambda: cb.setImage(img))
                return cb.image() == img
            else:
                write(lambda: cb.setText(entry.get("text", "")))
                return cb.text() == entry.get("text", "")
        except Exception:
            log.exception("Failed to put a clip on the clipboard")
            return False

    def _set_clip_paused(self, paused):
        if self.clipwatch:
            self.clipwatch.set_paused(paused)
        self.config["clipboard_paused"] = bool(paused)
        save_config(self.config)
        if self._clip_picker:
            self._clip_picker.refresh_capture_status()
        window = self.ui._win
        if window is not None:
            window._clip_pause_sw.blockSignals(True)
            window._clip_pause_sw.setChecked(bool(paused))
            window._clip_pause_sw.blockSignals(False)

    def _model_status(self):
        """Snapshot of the transcription engine for the settings UI.

        state: 'loading' while a load is in flight, 'ready' once the model sits
        in memory, 'released' after _resource_poll freed it (idle / fullscreen).
        A released model is normal, not an error — it reloads on the next press.
        """
        if IS_MAC and not self.transcriber.download.ready():
            state = "needs_download"
        elif self._loading:
            state = "loading"
        elif getattr(self, "_load_error", False) is True:
            state = "error"
        elif self.transcriber.is_loaded():
            state = "ready"
        else:
            state = "released"
        setup_hint = ""
        if IS_MAC:
            from macos_system import accessibility_allowed, microphone_status
            if microphone_status() != 3:
                setup_hint = "כדי להכתיב, יש לאשר גישה למיקרופון בהכנת ה־Mac."
            elif not accessibility_allowed():
                setup_hint = "כדי להדביק את התמלול, יש לאשר נגישות בהכנת ה־Mac."
        return {
            "setup_hint": setup_hint,
            "state": "paused" if getattr(self, "_fullscreen_paused", False) else state,
            "device": self.transcriber.device or "",
            "model": self.config.get("model", ""),
            "fallback": self.transcriber.fallback_reason,
        }

    def _check_update(self):
        """Return the latest published version string (e.g. '1.8.1'), or None on
        failure. Called from a worker thread by the settings UI."""
        try:
            if IS_MAC:
                from macos_updates import check
                latest, self._mac_update_url = check()
                return latest
            import json
            import urllib.request
            url = "https://api.github.com/repos/MatanCH2020/MyWhisper/releases/latest"
            req = urllib.request.Request(url, headers={"User-Agent": "MyWhisper"})
            with urllib.request.urlopen(req, timeout=8) as r:
                return (json.load(r).get("tag_name") or "").lstrip("v") or None
        except Exception:
            log.exception("Update check failed")
            return None

    def _do_update(self):
        """Prepare in the background while the current installation stays usable."""
        if IS_MAC:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            url = getattr(self, "_mac_update_url", None)
            return bool(url and QDesktopServices.openUrl(QUrl(url)))
        if (self._updating or self._state != State.IDLE or self._loading
                or getattr(self, "_finishing_live", None)):
            return False
        self._updating = True
        root = Path(__file__).resolve().parent.parent
        def prepare():
            try:
                tag, backup = updater.prepare_window_update(
                    root, lambda pct: self._update_stage.emit("מגבה את הגרסה המותקנת…", pct))
                self._update_stage.emit("מעביר את ההתקנה לחלון העדכון…", -1)
                updater.launch_window(root, tag, backup)
                self._update_prepared.emit(tag, "")
            except Exception as exc:
                log.exception("Update preparation failed")
                detail = "לא ניתן להשלים את ההכנה לעדכון. אפשר לנסות שוב מתוך ההגדרות."
                if "Local changes" in str(exc):
                    detail = "העדכון נעצר כי נמצאו שינויים מקומיים בתיקיית ההתקנה."
                elif "disk space" in str(exc) or getattr(exc, "winerror", None) == 112:
                    detail = "אין מספיק מקום פנוי לגיבוי. פנה מקום ונסה שוב."
                elif "window could not start" in str(exc):
                    detail = "חלון העדכון לא נפתח. סגור ופתח את האפליקציה ונסה שוב."
                self._update_prepared.emit("", detail)
        threading.Thread(target=prepare, daemon=True).start()
        return True

    @Slot(str, str)
    def _launch_update(self, tag, error):
        if self._closing:
            return
        if error:
            self._updating = False
            self.ui.show_update_stage(error, failed=True)
            self.tray.notify("MyWhisper — העדכון נעצר", error, "warning")
            return
        self.quit()


    def toggle(self):
        if self._closing or self._updating:
            return
        if self._sync_fullscreen():
            return
        if IS_MAC and not self.transcriber.download.ready():
            self.open_mac_setup()
            return
        log.info("Hotkey toggle triggered.")
        if getattr(self, "_opening_live", None):
            self._opening_live()
            return
        self._mark_used()
        with self._lock:
            if self._state == State.TRANSCRIBING:
                previous = getattr(self, "_live", None)
                if IS_MAC or not previous or not previous.start_next():
                    self.ui.feedback("busy")
                    return
                self._state = State.IDLE
                if self._sync_fullscreen():
                    return
            if not self.recorder.recording and not self.transcriber.is_loaded():
                cached = not IS_MAC and self.transcriber.cached_path is not None
                if not self._model_ever_ready and not cached:
                    self._start_load_async()
                    self.ui.feedback("loading")
                    # First-ever load may still be downloading — don't record yet.
                    self.tray.notify("MyWhisper",
                                     "מודל התמלול עדיין נטען — נסה שוב בעוד רגע.")
                    return
                # Cached cold start or idle release: warm up now. The transcription
                # worker waits for it. Recording itself needs no model.
                self._start_load_async()
            if self._state == State.TRANSCRIBING:
                return  # mid-transcription, ignore extra presses
            try:
                if not self.recorder.recording:
                    self._start_recording()
                else:
                    self._stop_and_transcribe()
            except SecureInput:
                self.cancel_recording()
                self.ui.feedback("blocked")
                self._dictation_notice("MyWhisper", "ההכתבה בוטלה בשדה סיסמה.")
            except MicrophoneUnavailable as error:
                self._recover_from_error(str(error))
            except Exception:
                # Most often: no microphone / no default input device, so
                # sounddevice fails to open the stream. Surface it instead of
                # dying silently inside the hotkey callback.
                log.exception("Recording toggle failed")
                self._recover_from_error()

    def _recover_from_error(self, message=None):
        if getattr(self, "_live", None):
            self._live.cancel()
        guard = getattr(self, "_destination_guard", None)
        if guard is not None:
            guard.close()
            self._destination_guard = None
        self._end_recording_hooks()
        try:
            self.recorder.stop()
        except Exception:
            pass
        self._state = State.IDLE
        self.tray.set_state("idle", "MyWhisper — שגיאה")
        self.ui.set_overlay_state("idle")
        self.ui.feedback("microphone")
        sounds.error()
        self.tray.notify(
            "MyWhisper — בעיית מיקרופון",
            message or "לא ניתן להתחיל הקלטה. ודא שמחובר מיקרופון והוא מוגדר כהתקן הקלט "
            "ברירת המחדל בהגדרות הקול של מערכת ההפעלה. פרטים ביומן האפליקציה.",
            "warning")

    def _classic_identity(self):
        if not IS_MAC and self.config.get("chatgpt_enabled") is True:
            return self.config.get("chatgpt_model", ""), self.chatgpt.generation
        return None

    def _classic_consent(self):
        identity = self._classic_identity()
        self._classic_allowed = None

        def answer(key):
            if self._state != State.RECORDING or identity != self._classic_identity():
                return
            if key == "confirm":
                self._classic_allowed = identity
            else:
                self._set_chatgpt_enabled(False)
            self.ui.live_confirmation(None)

        self.ui.live_confirmation(answer if identity else None)

    def _start_recording(self):
        if IS_MAC:
            from macos_system import microphone_status
            if microphone_status() != 3:
                self.open_mac_setup()
                raise MicrophoneUnavailable("יש לאשר גישה למיקרופון במסך הכנת ה־Mac.")
        self._classic_allowed = self._classic_identity()
        live = self.config.get("live_dictation") is True
        # UIA/COM can dispatch another WM_HOTKEY before LiveSession returns.
        # Stop the device promptly, but keep its raw samples local until the
        # destination (including password checks) has finished binding.
        stopping = background = False
        tail = error = None

        def stop_while_opening(*, fullscreen=False):
            nonlocal stopping, background, tail, error
            stopping = True
            background |= fullscreen
            if self.recorder.recording and tail is None and error is None:
                try:
                    tail = self.recorder.stop(raw=True)
                except Exception as exc:
                    error = exc

        self._opening_live = stop_while_opening if live else None
        try:
            self._destination_guard = DestinationGuard().start()
            if live:
                self._destination_guard.initial_clip = clipboard_generation()
            self.recorder.start()
            self._state = State.RECORDING
            if stopping:
                stop_while_opening()
            self.tray.set_state("recording", "MyWhisper — מקליט...")
            self.ui.set_overlay_state("recording")
            if live:
                self._live = LiveSession(self, self._destination_guard)
        finally:
            self._opening_live = None
        if error is not None:
            raise error
        if stopping:
            self._stop_and_transcribe(background=background, tail=tail)
            return
        sounds.start_recording()
        # Esc cancels the recording without transcribing (registered only while
        # recording, so Esc behaves normally the rest of the time). Runs on the
        # GUI thread, same as the toggle, since both arrive via WM_HOTKEY.
        self._esc_hook = TempHotkey("esc", self.cancel_recording)
        self._esc_hook.start()
        max_sec = self.config.get("max_record_seconds", 600)
        if max_sec and max_sec > 0:
            # QTimer (not threading.Timer) so _auto_stop fires on the GUI thread
            # — hotkey (un)registration must stay on the thread that owns it.
            self._max_timer = QTimer()
            self._max_timer.setSingleShot(True)
            self._max_timer.timeout.connect(self._auto_stop)
            self._max_timer.start(int(max_sec * 1000))

    def _end_recording_hooks(self):
        """Remove the Esc hotkey and the auto-stop timer (recording is over)."""
        if hasattr(getattr(self, "ui", None), "live_confirmation"):
            self.ui.live_confirmation(None)
        if self._esc_hook is not None:
            self._esc_hook.stop()
            self._esc_hook = None
        if self._max_timer is not None:
            self._max_timer.stop()
            self._max_timer = None

    def cancel_recording(self):
        """Discard the current recording without transcribing (Esc)."""
        with self._lock:
            if self._state != State.RECORDING:
                return
            self._end_recording_hooks()
            if getattr(self, "_live", None):
                self._live.cancel()
            guard = getattr(self, "_destination_guard", None)
            if guard is not None:
                guard.close()
                self._destination_guard = None
            try:
                if self.recorder.recording:
                    self.recorder.stop()  # audio discarded
            except Exception:
                log.exception("Microphone failed while cancelling")
            finally:
                self._state = State.IDLE
            sounds.stop_recording()
            self.tray.set_state("idle", "MyWhisper — מוכן")
            self.ui.set_overlay_state("idle")
            self.ui.feedback("cancelled")
            log.info("Recording cancelled (Esc).")

    def _auto_stop(self):
        """Stop-and-transcribe when the recording cap is reached (forgotten mic)."""
        with self._lock:
            if self._state == State.TRANSCRIBING or not self.recorder.recording:
                return
            log.warning("Max recording length reached — stopping automatically.")
            try:
                self._stop_and_transcribe()
            except Exception:
                log.exception("Microphone failed during automatic stop")
                self._recover_from_error()

    def _stop_and_transcribe(self, background=False, *, tail=None):
        if getattr(self, "_live", None):
            self._state = State.TRANSCRIBING
            self._end_recording_hooks()
            if tail is None:
                tail = self.recorder.stop(raw=True)
            if not background:
                sounds.stop_recording()
                self.tray.set_state("transcribing", "MyWhisper — משלים תמלול...")
                self.ui.set_overlay_state("transcribing")
            self._live.stop(tail, background)
            return
        guard = getattr(self, "_destination_guard", None)
        if background and guard is not None:
            guard.close()
        self._destination_guard = None if background else guard or DestinationGuard().start()
        destination = 0 if background else self._destination_guard
        self._state = State.TRANSCRIBING
        self._end_recording_hooks()
        audio = self.recorder.stop()
        if not background:
            sounds.stop_recording()
            self.tray.set_state("transcribing", "MyWhisper — מתמלל...")
            self.ui.set_overlay_state("transcribing")
        # Run the heavy work off the hotkey thread so the UI stays responsive.
        identity = self._classic_identity()
        cloud_request = ((True, *identity) if identity and identity == getattr(self, "_classic_allowed", None)
                         else (False, "", None))
        threading.Thread(target=self._worker, args=(audio, destination, cloud_request), daemon=True).start()

    def _worker(self, audio, destination=None, cloud_request=None):
        if destination is None:
            destination = foreground_window()
        # Capture mode before transcription starts. A later opt-in/account change
        # must never send an already captured local recording to another account.
        if cloud_request is None:
            cloud_request = (not IS_MAC and self.config.get("chatgpt_enabled") is True,
                             self.config.get("chatgpt_model", ""), None)
        cloud, cloud_model, generation = cloud_request
        outcome = "error"
        try:
            text = self.transcriber.transcribe(
                audio, hotwords=corrections.bias_terms(),
                glossary=corrections.english_terms())
            if text:
                logical = corrections.apply(text)
                if any(screen(t, final=True) != "allow" for t in (text, logical)):
                    outcome = "blocked"
                    self._dictation_notice("MyWhisper", "זוהה חשש למידע רגיש. התמלול לא נשמר.")
                    return
                original = logical
                edit = None
                if cloud:
                    if not getattr(self, "_fullscreen_paused", False):
                        self.ui.set_overlay_state("polishing")
                    edit = self.text_editor.edit(logical, cloud_model, **(
                        {"generation": generation} if generation is not None else {}))
                    if edit.status == "edited" and clipped_edit(original, edit.text):
                        from dataclasses import replace
                        edit = replace(edit, text=original, status="incomplete")
                    logical = edit.text
                    if screen(logical, final=True) != "allow":
                        outcome = "blocked"
                        self._dictation_notice("MyWhisper", "זוהה חשש למידע רגיש. התמלול לא נשמר.")
                        return
                    if edit.status in ("quota", "ineligible", "authorization", "unsupported"):
                        self.chatgpt.error = edit.status
                        self._set_chatgpt_enabled(False)
                    if edit.status not in ("edited", "unchanged"):
                        hint = {"timeout": "העריכה התעכבה", "quota": "מכסת ChatGPT אינה זמינה; העריכה כובתה",
                                "ineligible": "החשבון אינו זכאי; העריכה כובתה",
                                "authorization": "נדרש חיבור מחדש לחשבון ChatGPT; העריכה כובתה"}.get(
                                    edit.status, "העריכה לא הושלמה")
                        self._dictation_notice("MyWhisper — חזרה לתמלול מקומי",
                                               hint + " — התוצאה היא התמלול המקומי, ללא עיבוד ענן.", duration_ms=8000)
                saved = history.add(logical, **({"original_text": original, "edit_status": edit.status,
                                        "edit_ms": edit.elapsed_ms, "edit_model": edit.model} if edit else {}))
                outcome = "save_error" if saved is False else "history"
                # Refresh an open history page so the new card appears on its
                # own (no-op when the window is closed / hidden).
                self.ui.notify_transcription()
                if self.config.get("clipboard_history", True):
                    if clips.add_text(logical) is not None:
                        self._clips_changed.emit()
                original_check = (destination.unchanged if isinstance(destination, DestinationGuard)
                                  else lambda: same_destination(destination))
                def destination_check():
                    return (not (self.config.get("release_on_fullscreen", True)
                                 and foreground_is_fullscreen()) and original_check())
                if getattr(self, "_fullscreen_paused", False) or not destination_check():
                    if not getattr(self, "_fullscreen_paused", False):
                        self._dictation_notice("MyWhisper — הטקסט מוכן",
                                         "החלון הפעיל השתנה. הטקסט נשמר בהיסטוריה ומוכן להעתקה.")
                    return
                out = logical
                if self.config.get("bidi_isolate", True):
                    out = corrections.format_bidi(logical)  # keep English LTR in RTL
                paste_options = {}
                if self.clipwatch:
                    if IS_MAC:
                        self.clipwatch.suppress(
                            2.0 + float(self.config.get("clipboard_restore_delay", 0.5)))
                    else:
                        paste_options["on_clipboard_write"] = self.clipwatch.record_own_sequence
                delivered = paste_text(out, self.config.get("restore_clipboard", True),
                           self.config.get("clipboard_restore_delay", 0.5),
                           destination_check=destination_check, **paste_options)
                if delivered is not True:
                    reason = ("תוכן הלוח השתנה." if delivered is CLIPBOARD_CHANGED
                              else "לא ניתן לוודא שהחלון הפעיל נשאר זהה.")
                    hint = ("התמלול ממתין בהיסטוריה." if saved is True
                            else "לא ניתן לאמת את שמירת התמלול.")
                    self._dictation_notice("MyWhisper — הטקסט לא הודבק", reason + " " + hint)
                    log.info("Automatic paste withheld. History confirmed: %s", saved is True)
                else:
                    outcome = "save_error" if saved is False else "done"
                    log.info("Paste shortcut attempted (%d characters)", len(logical))
            else:
                log.info("(empty transcription)")
                if not getattr(self, "_fullscreen_paused", False):
                    sounds.error()
                diagnostic = getattr(self.transcriber, "last_diagnostics", {})
                silent = isinstance(diagnostic, dict) and diagnostic.get("silent", False)
                outcome = "silent" if silent else "empty"
                self._dictation_notice(
                    "MyWhisper — קלט שקט" if silent else "MyWhisper — לא זוהה דיבור",
                    ("לא התקבל קול מהמיקרופון. בדוק חיבור, השתקה ובחירת מיקרופון בהגדרות."
                     if silent else "התקבל אודיו אך לא התקבל טקסט מזוהה. בדוק את מד העוצמה "
                     "בהגדרות המיקרופון ונסה שוב."), "warning")
        except Exception:
            log.exception("Transcription failed")
            if not getattr(self, "_fullscreen_paused", False):
                sounds.error()
            self._dictation_notice("MyWhisper — התמלול לא הושלם",
                             "אפשר לנסות שוב. אם הטקסט כבר נשמר, הוא זמין בהיסטוריה.", "warning")
        finally:
            if destination and not getattr(self, "_fullscreen_paused", False):
                self.ui.feedback(outcome)
            self._worker_finished.emit()

    def _dictation_notice(self, *args, **kwargs):
        if (not getattr(self, "_fullscreen_paused", False)
                and not (self.config.get("release_on_fullscreen", True)
                         and foreground_is_fullscreen())):
            self.tray.notify(*args, **kwargs)

    @Slot()
    def _finish_transcription(self):
        guard = getattr(self, "_destination_guard", None)
        if guard is not None:
            guard.close()
            self._destination_guard = None
        self._state = State.IDLE
        self._mark_used()
        if not self._closing:
            self.ui.set_overlay_state("idle")
            self._resource_poll()
            if not self._fullscreen_paused:
                self.tray.set_state("idle", "MyWhisper — מוכן")

    def start(self):
        self._sync_fullscreen()
        try:
            self.hotkeys.start()
            self._hotkey_ready = not self._fullscreen_paused
        except Exception:
            self._hotkey_ready = False
            log.exception("Hotkey registration failed")
            hk = self.config.get("hotkey")
            QTimer.singleShot(1500, lambda: self.tray.notify(
                "MyWhisper — הקיצור תפוס",
                f"לא ניתן לרשום את הקיצור '{hk}' — כנראה תפוס בתוכנה אחרת. "
                "פתח הגדרות ← קיצור מקלדת ובחר צירוף אחר.", "warning"))
        if self.clip_hotkeys is not None:
            # Non-fatal: dictation must still work if only this combo is taken.
            try:
                self.clip_hotkeys.start()
            except Exception:
                log.exception("Clipboard hotkey registration failed")
                ck = self.config.get("clipboard_hotkey")
                QTimer.singleShot(2000, lambda: self.tray.notify(
                    "MyWhisper — קיצור הלוח תפוס",
                    f"לא ניתן לרשום את '{ck}' להיסטוריית ההעתקות — תפוס בתוכנה "
                    "אחרת. אפשר לבחור צירוף אחר בהגדרות.", "warning"))
        if not has_input_device():
            QTimer.singleShot(2500, lambda: self.tray.notify(
                "MyWhisper — לא נמצא מיקרופון",
                "לא זוהה התקן הקלטה. חבר מיקרופון והגדר אותו בהגדרות הקול של המערכת "
                "(הגדרות ← מערכת ← קול), אחרת ההקלטה לא תעבוד.", "warning"))
        self._start_load_async()
        # If loading is still going after a few seconds (first-run download),
        # tell the user what's happening instead of looking dead.
        hint = threading.Timer(4.0, self._loading_hint)
        hint.daemon = True
        hint.start()
        # Poll for idle / fullscreen to release the model (runs on the GUI thread).
        self._resource_timer = QTimer()
        self._resource_timer.timeout.connect(self._resource_poll)
        self._resource_timer.start(1000)

    def _start_load_async(self):
        """Load (or reload) the model in the background if not already loading."""
        if self._sync_fullscreen():
            return
        if IS_MAC and not self.transcriber.download.ready():
            if not self._startup:
                self.open_mac_setup()
            return
        if self._loading or self.transcriber.is_loaded():
            return
        self._load_error = False
        self._loading = True
        self.tray.set_state("loading", "MyWhisper — טוען מודל...")
        threading.Thread(target=self._load_model, daemon=True).start()

    def _loading_hint(self):
        if getattr(self, "_fullscreen_paused", False):
            return
        if not self.transcriber.is_loaded():
            self.tray.notify(
                "MyWhisper — טוען מודל",
                "מודל התמלול נטען ברקע. בהפעלה הראשונה זו הורדה חד-פעמית "
                "של כ-3GB — סמל האפליקציה יהפוך אפור כשהכול מוכן.")

    def _load_model(self):
        try:
            self.transcriber.load()
            if (not IS_MAC and not self._model_ever_ready and not self._closing
                    and not self._fullscreen_paused and self._state == State.IDLE
                    and self.config.get("live_dictation") is True):
                self.transcriber.warm_preview()
        except Exception:
            log.exception("Model load failed")
            self._load_finished.emit(False)
            return
        self._load_finished.emit(True)

    @Slot(bool)
    def _finish_load(self, succeeded):
        self._loading = False
        self._load_error = not succeeded
        if self._closing:
            return
        if self._sync_fullscreen():
            if self._state == State.IDLE and self.transcriber.is_loaded():
                self._release_model("fullscreen app")
            return
        if not succeeded:
            self.tray.set_state("idle", "MyWhisper — שגיאה בטעינת המודל")
            self.tray.notify("MyWhisper — שגיאה",
                             "טעינת מודל התמלול נכשלה. בדוק את mywhisper.log.",
                             "warning")
            return
        first_ready = not self._model_ever_ready
        self._model_ever_ready = True
        self._mark_used()  # start the idle countdown now that it's loaded
        # Don't clobber an active recording/transcribing state if this was a
        # background reload triggered mid-use.
        if not self.recorder.recording and self._state == State.IDLE:
            self.tray.set_state("idle", "MyWhisper — מוכן")
        log.info("Model ready. Press the hotkey to dictate. (Quit from the tray icon.)")
        # A silent GPU->CPU fallback would otherwise only show as 10x slower
        # transcription; surface it once (on the first load).
        if first_ready and self.transcriber.fallback_reason:
            self.tray.notify(
                "MyWhisper — מצב CPU",
                "טעינת ה-GPU נכשלה, התמלול ירוץ על המעבד (איטי יותר). "
                "בדוק דרייבר NVIDIA וספריות CUDA (setup.ps1).", "warning")
        elif first_ready and self._startup and self._hotkey_ready and self._state == State.IDLE:
            mic_name = self.config.get("input_device")
            mic_available = (any(name == mic_name for _, name in list_input_devices())
                             if mic_name else has_input_device())
            if mic_available:
                self.tray.notify(
                    "MyWhisper — מוכן להכתבה",
                    f"התוכנה פועלת ברקע. להקלטה לחץ {self.config.get('hotkey', 'ctrl+space')}.",
                    duration_ms=4000)

    # ---- resource management: release the model when idle / gaming ----
    def _mark_used(self):
        self._last_used = time.monotonic()

    def _resource_poll(self):
        """On the GUI thread every few seconds: free the model when the app has
        been idle or a fullscreen game/video is in the foreground."""
        paused = self._sync_fullscreen()
        if (self._state != State.IDLE or self._loading or getattr(self, "_finishing_live", None)
                or not self.transcriber.is_loaded()):
            return
        if paused:
            self._release_model("fullscreen app")
            return
        mins = self.config.get("idle_release_minutes", 10)
        if mins and (time.monotonic() - self._last_used) >= mins * 60:
            self._release_model("idle")
            return

    def _sync_fullscreen(self):
        """GUI-thread transition: release the recording shortcut to the game."""
        paused = bool(self.config.get("release_on_fullscreen", True)
                      and foreground_is_fullscreen())
        if paused == getattr(self, "_fullscreen_paused", False):
            return paused
        self._fullscreen_paused = paused
        if paused:
            self.hotkeys.pause()
            self._hotkey_ready = False
            self.ui.feedback("hide")
            self.ui.set_overlay_state("idle")
            self.tray.set_state("paused", "MyWhisper — מושהה במסך מלא (הקלטה כבויה)")
            if getattr(self, "_live", None):
                self._live.suspend()
            if getattr(self, "_opening_live", None):
                self._opening_live(fullscreen=True)
            elif self.recorder.recording:
                try:
                    self._stop_and_transcribe(background=True)
                except Exception:
                    log.exception("Could not finish capture on fullscreen entry")
                    if getattr(self, "_live", None):
                        self._live.cancel()
                    self._end_recording_hooks()
                    self._state = State.IDLE
            log.info("Fullscreen: dictation shortcut paused")
        else:
            try:
                self.hotkeys.resume()
                self._hotkey_ready = True
            except (OSError, ValueError):
                self._hotkey_ready = False
                log.exception("Could not restore dictation shortcut")
                self.tray.notify("MyWhisper — הקיצור תפוס",
                                 "קיצור ההקלטה נתפס בתוכנה אחרת בזמן ההשהיה. בחר קיצור בהגדרות.", "warning")
            self.tray.set_state("idle", "MyWhisper — מוכן (המודל ייטען לפי הצורך)")
            log.info("Fullscreen ended: dictation shortcut resumed; model stays unloaded")
        return paused

    def _release_model(self, reason):
        self.transcriber.unload()
        if not getattr(self, "_fullscreen_paused", False):
            self.tray.set_state("idle", "MyWhisper — במצב חיסכון (לחץ קיצור להעיר)")
        log.info("Model released to free resources (%s).", reason)

    def quit(self):
        # Let an in-flight transcription finish and paste before tearing down Qt.
        if self._state == State.TRANSCRIBING or self._loading or getattr(self, "_finishing_live", None):
            self.tray.notify("MyWhisper", "יש להמתין לסיום הפעולה לפני יציאה או עדכון.")
            return
        self._closing = True
        if not IS_MAC:
            self._cloud_timer.stop()
            self.chatgpt.close()
            self.text_editor.cancel()
            self.history_scanner.cancel()
            self.cloud_http.close()
        elif hasattr(self, "_mac_setup"):
            self._mac_setup.cancel_download()
        if self.recorder.recording:
            self.cancel_recording()
        self.mic_monitor.stop()
        if self.clip_hotkeys:
            self.clip_hotkeys.stop()
        if self.clipwatch:
            self.clipwatch.close()
        try:
            self.hotkeys.stop()
        except Exception:
            pass
        if self._resource_timer is not None:
            self._resource_timer.stop()
        self._end_recording_hooks()
        self.tray.stop()  # hide now, or the icon ghosts in the tray until hover
        self.ui.request_quit()  # ask the Qt event loop to quit


def main():
    # QApplication must exist before any widget (tray / overlay / windows).
    qapp = QApplication.instance() or QApplication(sys.argv)
    if IS_MAC:
        from macos_dispatch import initialize
        initialize()
        from macos_setup import system_problem
        from PySide6.QtWidgets import QMessageBox
        problem = system_problem()
        if problem:
            QMessageBox.warning(None, "MyWhisper — דרישות הבטא", problem)
            return
    qapp.setQuitOnLastWindowClosed(False)  # closing settings keeps the tray alive
    # Own taskbar identity: without an explicit AppUserModelID Windows groups
    # the window under python.exe and shows the Python icon.
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "MatanDigital.MyWhisper")
    except Exception:
        pass
    icon_path = Path(__file__).resolve().parent / "assets" / "icon.ico"
    if icon_path.exists():
        qapp.setWindowIcon(QIcon(str(icon_path)))
    startup = "--startup" in sys.argv[1:]
    app = Mywishper(startup=startup)  # loads the Whisper model
    app.start()
    # Open the window shortly after the event loop starts so it's visibly "there"
    # on launch (it also lives in the tray; closing the window keeps it running).
    if not startup:
        QTimer.singleShot(300, app.ui.open_settings)
    sys.exit(qapp.exec())


if __name__ == "__main__":
    main()
