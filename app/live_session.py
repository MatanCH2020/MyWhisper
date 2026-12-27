"""Qt owner of a single live dictation. Workers cannot write to external editors."""
from dataclasses import dataclass, field
import logging
import re
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal

from platform_support import IS_MAC
import clips
import corrections
import history
from live_audio import AudioWorker, LiveDecoder, truncated_prefix
from live_field import Draft, current_field
from live_privacy import STYLES, live_consent, preserves_literals, screen

log = logging.getLogger("live")
FINAL_EDIT_SECONDS = 8
_RETROACTIVE = re.compile(r"(?:בעצם|סליחה|התכוונתי|תיקון|במקום|תנסח|נסח|תכתוב|תכתוב מחדש|"
                          r"תערוך|תקצר|תוסיף|תשנה|תרגם|תתקן|תמחק|תחליף|כל ההודעה|כל הטקסט)")


@dataclass
class Request:
    start: int
    stop: int
    source: str
    revision: int
    identity: tuple
    profile: str
    prior: tuple
    cancelled: threading.Event = field(default_factory=threading.Event)


def joined(parts):
    return " ".join(x.strip() for x in parts if x.strip())


def clipped_edit(source, result):
    # Respect explicit requests to shorten, remove or replace content.
    return (truncated_prefix(source, result)
            and not re.search(r"תקצר|קצר לי|תסכם|סכם לי|תמחק|רק את|במילה אחת|"
                              r"תשאיר רק|תשנה ל|תחליף|התכוונתי|בעצם|\b(?:shorten|summari[sz]e|only)\b",
                              source, re.I))


def clipboard_generation():
    """Never read clipboard contents to decide whether to write."""
    import sys
    if sys.platform == "win32":
        import ctypes
        return ctypes.windll.user32.GetClipboardSequenceNumber() or None
    if sys.platform == "darwin":
        import AppKit
        return AppKit.NSPasteboard.generalPasteboard().changeCount()
    return None


class LiveSession(QObject):
    decoded = Signal(object)
    edited = Signal(object, object)

    def __init__(self, app, guard, *, target=None):
        super().__init__()
        self.app, self.guard = app, guard
        self.config = app.config
        display = corrections.format_bidi if self.config.get("bidi_isolate", True) else lambda s: s
        self.initial_clip = (guard.initial_clip if hasattr(guard, "initial_clip") else clipboard_generation())
        self.draft = Draft(target if target is not None else current_field(guard), guard, display)
        field = self.draft.field
        self.copy_only = field is None
        style = getattr(field, "profile", "neutral")
        self.profile = (style if isinstance(style, str) and style in STYLES
                        and self.config.get("smart_style", True) is True else "neutral")
        self.single_line = bool(getattr(field, "single_line", False))
        self.status = None
        self.edit_floor = 0
        self.active = True
        self.background = self.stopping = self.final = self.held = False
        self.parts, self.raw, self.rendered = [], [], []
        self.closed = self.rewrite_start = 0
        self.cloud_warning = False
        self.pending_edit = None
        self.retired = False
        self.polishing = False
        self.final_deadline = None
        self.samples = self.boundary = 0
        self.last_revision = self.draft.revision
        self.ticket = None
        self.waiting = None
        self.last_sent = None
        self.identity = self._identity()
        self.permitted = bool(self.identity)
        self.live = self._live_allowed()
        self.confirming = False
        self.decoded.connect(self._decoded)
        self.edited.connect(self._edited)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        chunks, rate = app.recorder.take_live()
        decoder = LiveDecoder(app.transcriber, rate, hotwords=corrections.bias_terms(),
                              glossary=corrections.english_terms())
        self.worker = AudioWorker(decoder, self.decoded.emit)
        self.samples += sum(c.size for c in chunks)
        self.worker.submit(chunks)
        self.timer.start(80)
        self._status()

    def _identity(self):
        auth = getattr(self.app, "chatgpt", None)
        if not IS_MAC and auth is not None and self.config.get("chatgpt_enabled") is True:
            with auth.lock:
                if auth.enabled:
                    return (auth.generation, auth.data.get("active", ""), self.config.get("chatgpt_model", ""))
        return None

    def _live_allowed(self):
        return bool(self.identity and self.permitted and live_consent(self.config, self.identity[1]))

    def _cancel_request(self):
        self.waiting = self.pending_edit = None
        if self.ticket:
            self.ticket.cancelled.set()
            self.ticket = None
            self.app.text_editor.cancel()

    def sync_mode(self):
        identity = self._identity()
        if identity != self.identity:
            self._cancel_request()
            self.permitted = False
            self.confirming = bool(identity and not self.stopping)
            self.identity = identity
            self.last_sent = None
        if self.live and not self._live_allowed():
            self._cancel_request()
            self.live = False
        self._status()

    def action(self, key):
        if not self.active or self.stopping:
            return
        if key in ("confirm", "decline") and self.confirming:
            if self._identity() != self.identity:
                self.sync_mode()
                return
            self.confirming = False
            if key == "confirm":
                self.permitted = True
                self.live = self._live_allowed()
                if self.live and self.closed:
                    self.rewrite_start = self.closed
                    self._enqueue(0, self.closed)
            else:
                self.app._set_chatgpt_enabled(False)
                self.sync_mode()
        self._status()

    def tick(self):
        if not self.active or self.retired:
            return
        try:
            if not self.background and hasattr(self.app, "_sync_fullscreen"):
                self.app._sync_fullscreen()
                if not self.active:
                    return
            self.sync_mode()
            if not self.stopping:
                chunks, _ = self.app.recorder.take_live()
                self.samples += sum(c.size for c in chunks)
                self.worker.submit(chunks)
            if not self.background:
                retry = self.draft.paused
                self._poll_target()
                if retry and not self.held and not self.draft.paused:
                    self._render()
                self._status()
                if self.pending_edit and not self.draft.paused:
                    pending, self.pending_edit = self.pending_edit, None
                    self._edited(*pending)
                    return
            if self.final_deadline and self.ticket and time.monotonic() >= self.final_deadline:
                self.cloud_warning = True
                self._cancel_request()
                self.app._dictation_notice("MyWhisper", "השכתוב התעכב. נשמר הנוסח הזמין.")
            if self.final and self.active:
                self._settle()
        except Exception:
            self._fail("לא ניתן להמשיך בתמלול החי.")

    def _history_only(self):
        # The user's dictation is still available even if a field never
        # acknowledged a write. Never reattach or infer a clipboard remainder.
        return (self.draft.detached and self.draft.reason == "ack_timeout"
                and not self.background and self.guard.unchanged())

    def _same_revision(self, request):
        # Detaching freezes the range and advances its revision exactly once.
        # An answer crossing only that boundary is usable for history alone.
        return (request.revision == self.draft.revision
                or (self._history_only() and request.revision + 1 == self.draft.revision))

    def _poll_target(self):
        self.draft.poll()
        if self.draft.detached and not self.copy_only and not self._history_only():
            # A real destination change still cancels outstanding work.
            self._cancel_request()
            self.permitted = False
        if self.draft.revision != self.last_revision:
            self.last_revision = self.draft.revision
            if self.ticket and not self._same_revision(self.ticket):
                self._cancel_request()
            if not self.draft.detached and not self.draft.selecting:
                self.boundary = self.samples
                if self.boundary and not self.stopping:
                    self.worker.split()
                self.edit_floor = self.rewrite_start = len(self.parts)

    def suspend(self):
        self.background = True
        self.draft.detach()
        self._cancel_request()
        self.permitted = False

    def stop(self, tail, background):
        self.stopping = True
        self.confirming = False
        self._status()
        if background:
            self.suspend()
        self.samples += len(tail)
        self.worker.submit([tail] if len(tail) else [], True)

    def start_next(self):
        """Release a stopped session without letting a late callback own the new one."""
        if not self.stopping or not self.active or self.background:
            return False
        if not self.final and getattr(self.app, "_finishing_live", None) is not None:
            return False
        self._cancel_request()
        if self.final:
            # The final local result is already available. Do not write again
            # on behalf of the old session once the next capture is requested.
            if self.draft.paused or self.draft.insert_only:
                self.draft.detach("next_recording")
            self._finish()
            return not self.active
        # A final local decode may still contain words not seen in previews.
        # Retain its worker until it can save history, with no field or UI rights.
        self.draft.detach("next_recording")
        self.suspend()
        self.retired = True
        self.timer.stop()
        self.app._finishing_live = self
        self.app._live = None
        self.guard.close()
        self.app._destination_guard = None
        self.app._dictation_notice("MyWhisper", "התמלול הקודם יושלם בהיסטוריה.")
        return True

    def cancel(self):
        if not self.active:
            return
        if not self.background:
            self.draft.cancel()
        self._close()

    def _close(self):
        self.active = False
        self.timer.stop()
        self.worker.cancel()
        self._cancel_request()
        if not self.retired:
            self.app.ui.live_confirmation(None)
        if self.draft.reason == "target":
            log.info("Live guard cause=%s framed=%d whole=%d",
                     getattr(self.draft, "blocked_by", None) or getattr(self.guard, "blocked_by", None)
                     or ("background" if self.background else "focus"),
                     bool(getattr(self.guard, "verified_accessible_edit", False)),
                     bool(getattr(self.draft.field, "whole_draft", False)))
        log.info("Live end reason=%s verified_updates=%d",
                 self.draft.reason or ("finished" if self.final else "cancelled"), self.draft.updates)
        if hasattr(self.draft.field, "close"):
            self.draft.field.close()
        if self.retired:
            self.app._finishing_live = None
        else:
            self.app._live = None

    def _fail(self, reason, outcome="error"):
        if not self.active:
            return
        self.cancel()
        if self.retired:
            return
        if self.app.recorder.recording:
            self.app.cancel_recording()
        else:
            self.app._finish_transcription()
        if not self.background:
            self.app.ui.feedback(outcome)
        self.app._dictation_notice("MyWhisper", reason)

    def _screen(self, *texts, final=False):
        decisions = [screen(t, final=final) for t in set(texts) if t]
        if "block" in decisions:
            self._fail("זוהה חשש למידע רגיש. ההכתבה נעצרה ולא נשמרה.", "blocked")
            return False
        self.held = "hold" in decisions
        if self.held:
            self._cancel_request()
            self._status()
        return not self.held

    def _decoded(self, segment):
        if not self.active or self.final:
            return
        if segment is None:
            self._fail("התמלול החי נכשל. אפשר לנסות שוב או לכבות אותו בהגדרות.")
            return
        try:
            self._accept(segment)
        except Exception as error:
            log.warning("Live update failed: %s", type(error).__name__)
            self._fail("לא ניתן להשלים את ההכתבה.")

    def _accept(self, segment):
        if not self.retired:
            self.sync_mode()
        if not self.background:
            self._poll_target()
        i = segment.index
        while len(self.parts) <= i:
            self.parts.append("")
            self.raw.append("")
            self.rendered.append("")
        self.raw[i] = segment.text
        self.parts[i] = self.rendered[i] = corrections.apply(segment.text)
        self.final = segment.final
        if self.final:
            # One total wait even when an earlier request and a queued rewrite overlap.
            self.final_deadline = time.monotonic() + FINAL_EDIT_SECONDS
        if not self._screen(joined(self.raw), joined(self.parts), joined(self.rendered),
                            segment.reconciled, final=self.final):
            return
        if not self.background and hasattr(self.app, "_sync_fullscreen"):
            self.app._sync_fullscreen()
            if not self.active:
                return
        if (segment.reconciled and not self.live and not self.boundary
                and not truncated_prefix(joined(self.raw), segment.reconciled)
                and (self.retired or not self.draft.frozen)):
            result = corrections.apply(segment.reconciled)
            if not self._screen(result, final=True):
                return
            self.parts = [result]
            self.rendered = [result]
        if self.boundary and segment.end <= self.boundary and not self.draft.detached:
            # Keep earlier audio in logical history but never replay it at the new caret.
            self.draft.frozen = joined(self.rendered)
            self.edit_floor = self.rewrite_start = len(self.parts)
        self._render()
        if not self.active or self.held:
            return
        if segment.closed:
            self.closed = len(self.parts)
            # A bounded decoder cut in continuous speech is not a natural pause.
            old = self.rewrite_start
            if self.permitted and self.live and not segment.forced and joined(self.parts[old:]):
                self.rewrite_start = self.closed
                scope = self.parts if segment.final else self.parts[old:]
                start = 0 if _RETROACTIVE.search(joined(scope)) else old
                self._enqueue(start, self.closed)
        if self.final:
            # Initial writing directions can also apply to speech after later pauses.
            if self.permitted and self.live and self.closed > 1 and _RETROACTIVE.search(joined(self.parts[:-1])):
                self._enqueue(0, self.closed)
            if self.permitted and not self.live:
                self._enqueue(0, len(self.parts))
            self._settle()

    def _render(self):
        if not self.background:
            text = joined(self.rendered)
            if self.single_line:
                text = " ".join(text.splitlines())
            if self._screen(text, final=self.final):
                self.draft.update(text)
                self._status()

    def _status(self):
        if self.background:
            return
        state = (self.confirming, self.held, self.copy_only, self.draft.detached,
                 self.draft.paused, self.draft.insert_only, self.stopping)
        if state == self.status:
            return
        self.status = state
        self.app.ui.live_confirmation(self.action if self.confirming else None)
        if self.stopping:
            return
        if self.held:
            key, label = "privacy", "בודק פרטיות"
        elif self.copy_only:
            key, label = "clipboard", "מקליט ללוח"
        elif self.draft.detached:
            key, label = "detached", "ממשיך בהיסטוריה"
        elif self.draft.paused:
            key, label = "paused", "ממתין לשדה"
        elif self.draft.insert_only:
            key, label = "deferred", "מקליט להוספה בסיום"
        else:
            key, label = "recording", "מקליט בשדה הפעיל"
        self.app.ui.feedback(key)
        tray = getattr(self.app, "tray", None)
        if tray:
            tray.set_state("recording", "MyWhisper — " + label)

    def _enqueue(self, start, stop):
        start = max(self.edit_floor, start)
        if start >= stop or (self.draft.detached and not self.copy_only and not self._history_only()):
            return
        if self.ticket:
            if (self.ticket.start == start and self.ticket.source == joined(self.parts[start:stop])
                    and not self.waiting):
                return
            self.waiting = (min(start, self.waiting[0]) if self.waiting else start, stop)
            return
        source = joined(self.parts[start:stop])
        if (not source or self.identity is None or not self.permitted or self.held
                or self.identity != self._identity() or screen(source, final=True) != "allow"
                or self.last_sent == (start, source)):
            return
        self.last_sent = (start, source)
        request = self.ticket = Request(start, stop, source, self.draft.revision, self.identity,
                                        self.profile, tuple(self.rendered[start:stop]))

        def work():
            try:
                result = self.app.text_editor.edit(source, request.identity[2],
                                                   generation=request.identity[0],
                                                   cancelled=request.cancelled,
                                                   profile=request.profile, single_line=self.single_line)
            except Exception:
                result = None
            if not request.cancelled.is_set():
                self.edited.emit(request, result)
        threading.Thread(target=work, name="LiveRewrite", daemon=True).start()

    def _edited(self, request, result):
        if not self.active or request is None or request is not self.ticket:
            return
        if not self.background and hasattr(self.app, "_sync_fullscreen"):
            self.app._sync_fullscreen()
            if not self.active or request is not self.ticket:
                return
        if self.final_deadline and time.monotonic() >= self.final_deadline:
            self.cloud_warning = True
            self._cancel_request()
            self.app._dictation_notice("MyWhisper", "השכתוב התעכב. נשמר הנוסח הזמין.")
            self._settle()
            return
        self.sync_mode()
        if self.ticket is not request:
            self._settle()
            return
        retry = self.draft.paused
        self._poll_target()
        if retry and not self.draft.paused and not self.held and not self.draft.detached:
            self._render()
        if self.ticket is not request:
            self._settle()
            return
        if self.draft.deadline is not None and result and result.status in ("edited", "unchanged"):
            # A successful cloud result can beat the editor's acknowledgement.
            # Recheck every ownership condition when the exact range is readable.
            self.pending_edit = request, result
            return
        self.ticket = None
        if (request.identity == self.identity and self.permitted and not self.cloud_warning
                and (not result or result.status in ("connection", "timeout", "incomplete", "invalid", "disabled"))):
            self.cloud_warning = True
            self.app._dictation_notice("MyWhisper", "השכתוב לא הושלם. הקטע נשאר בתמלול המקומי.")
        if request.identity == self.identity and self.permitted and result:
            if result.status in ("quota", "ineligible", "authorization", "unsupported"):
                self.cloud_warning = True
                self.app.chatgpt.error = result.status
                self.app._set_chatgpt_enabled(False)
                self.sync_mode()
                self.app._dictation_notice("MyWhisper", "העריכה בענן נעצרה. התמלול ממשיך במחשב.")
            elif (result.status in ("edited", "unchanged") and self._same_revision(request)
                  and request.profile == self.profile and not self.draft.paused
                  and request.prior == tuple(self.rendered[request.start:request.stop])
                  and request.source == joined(self.parts[request.start:request.stop])
                  and not self.held and result.text.strip() and self._screen(result.text, final=True)
                  and not clipped_edit(request.source, result.text)
                  and preserves_literals(request.source, result.text)):
                values = self.rendered.copy()
                values[request.start:request.stop] = [result.text] + [""]*(request.stop-request.start-1)
                if not self._screen(joined(values), final=True):
                    return
                self.rendered = values
                self._render()
            else:
                self.cloud_warning = True
        if not self.active:
            return
        if self.waiting:
            next_range, self.waiting = self.waiting, None
            self._enqueue(*next_range)
        self._settle()

    def _settle(self):
        if not self.active or not self.final:
            return
        if self.ticket:
            if not self.background and not self.polishing:
                self.polishing = True
                self.app.ui.set_overlay_state("polishing")
        elif self.draft.deadline is None:
            self._finish()

    def _finish(self):
        text = joined(self.rendered)
        if not self._screen(text, final=True):
            return
        if not self.background:
            self.draft.finish(" ".join(text.splitlines()) if self.single_line else text)
            if self.draft.deadline is not None:
                return
        self._close()
        try:
            self._save_result(text)
        finally:
            if not self.retired:
                self.app._finish_transcription()

    def _save_result(self, text):
        if text:
            original = joined(self.parts)
            saved = history.add(text, **({"original_text": original, "edit_status": "edited"}
                                 if original != text else {}))
            self.app.ui.notify_transcription()
            if self.config.get("clipboard_history", True) and clips.add_text(text) is not None:
                self.app._clips_changed.emit()
            if self.background:
                return
            draft = self.draft
            if self.copy_only:
                copy = text
            elif draft.detached and draft.reason != "ack_timeout" and draft.written and not draft.uncertain:
                copy = draft.pending
            else:
                copy = ""
            if (copy and screen(copy, final=True) == "allow" and self.initial_clip is not None
                    and clipboard_generation() == self.initial_clip and self.app.ui.copy_to_clipboard(copy)):
                self.app.ui.feedback("copied" if self.copy_only else "remainder")
                self.app._dictation_notice("MyWhisper", "התמלול הועתק ללוח." if self.copy_only
                                           else "רק המשך ההכתבה הועתק ללוח.")
            elif saved is False:
                self.app.ui.feedback("save_error")
            elif draft.detached or draft.paused or draft.uncertain:
                self.app.ui.feedback("edited_history" if original != text else "history")
                self.app._dictation_notice("MyWhisper", "השכתוב נשמר בהיסטוריה. הלוח לא השתנה."
                                           if original != text else "התמלול זמין בהיסטוריה. הלוח לא השתנה.")
            else:
                self.app.ui.feedback("local" if self.cloud_warning else "done")
        elif not self.background:
            self.app.ui.feedback("empty")
            self.app._dictation_notice("MyWhisper", "לא זוהה דיבור")
