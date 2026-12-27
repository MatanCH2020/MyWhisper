"""Qt owner of a single live dictation. Workers cannot write to external editors."""
from dataclasses import dataclass, field
import logging
import re
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal

import clips
import corrections
import history
from live_audio import AudioWorker, LiveDecoder
from live_field import Draft, current_field
from live_privacy import live_consent, screen

log = logging.getLogger("live")
_RETROACTIVE = re.compile(r"(?:בעצם|סליחה|התכוונתי|תיקון|במקום|תנסח|נסח|תכתוב|תכתוב מחדש|"
                          r"תערוך|תקצר|תוסיף|תשנה|תרגם|תתקן|תמחק|תחליף|כל ההודעה|כל הטקסט)")


@dataclass
class Request:
    start: int
    stop: int
    source: str
    revision: int
    identity: tuple
    cancelled: threading.Event = field(default_factory=threading.Event)


def joined(parts):
    return " ".join(x.strip() for x in parts if x.strip())


def clipboard_generation():
    """Never read clipboard contents to decide whether to write."""
    import sys
    if sys.platform == "win32":
        import ctypes
        return ctypes.windll.user32.GetClipboardSequenceNumber()
    if sys.platform == "darwin":
        import AppKit
        return AppKit.NSPasteboard.generalPasteboard().changeCount()
    return None


class LiveSession(QObject):
    decoded = Signal(object)
    edited = Signal(object, object)

    def __init__(self, app, panel, guard, *, target=None):
        super().__init__()
        self.app, self.panel, self.guard = app, panel, guard
        self.config = app.config
        display = corrections.format_bidi if self.config.get("bidi_isolate", True) else lambda s: s
        self.initial_clip = clipboard_generation()
        self.draft = Draft(target if target is not None else current_field(guard), guard, display)
        self.copy_only = self.draft.expected is None
        self.updates = 0
        self.active = True
        self.background = self.stopping = self.final = self.held = False
        self.parts, self.raw, self.rendered = [], [], []
        self.closed = self.rewrite_start = 0
        self.cloud_warning = False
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
        self.panel.reset()
        self.panel.action.connect(self.action)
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
        self._show()

    def _identity(self):
        auth = getattr(self.app, "chatgpt", None)
        if auth is not None and self.config.get("chatgpt_enabled") is True:
            with auth.lock:
                if auth.enabled:
                    return (auth.generation, auth.data.get("active", ""), self.config.get("chatgpt_model", ""))
        return None

    def _live_allowed(self):
        return bool(self.identity and self.permitted and live_consent(self.config, self.identity[1]))

    def _cancel_request(self):
        self.waiting = None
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
        if self.confirming:
            self._show()

    def action(self, key):
        if not self.active or self.stopping:
            return
        if key == "resume" and not self.held and self.draft.can_resume():
            # A new guard is needed for every explicit return, even to the same HWND.
            new_guard = type(self.guard)().start()
            if new_guard.unchanged() and self.draft.can_resume():
                self.guard.close()
                self.guard = self.draft.guard = self.app._destination_guard = new_guard
                self.draft.resume(joined(self.rendered))
            else:
                new_guard.close()
        elif key in ("confirm", "decline") and self.confirming:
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
        self._show()

    def tick(self):
        if not self.active:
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
                self._poll_target()
                self._show()
            if self.final_deadline and self.ticket and time.monotonic() >= self.final_deadline:
                self._cancel_request()
                self.app._dictation_notice("MyWhisper", "השכתוב התעכב. נשמר הנוסח הזמין.")
            if self.final and not self.ticket:
                self._settle()
        except Exception:
            self._fail("לא ניתן להמשיך בתמלול החי.")

    def _poll_target(self):
        self.draft.poll()
        if self.draft.revision != self.last_revision:
            self.last_revision = self.draft.revision
            if not self.draft.detached:
                self.boundary = self.samples

    def suspend(self):
        self.background = True
        self.draft.detach()
        self.panel.hide()
        self._cancel_request()
        self.permitted = False

    def stop(self, tail, background):
        self.stopping = True
        self.confirming = False
        if background:
            self.suspend()
        self.samples += len(tail)
        self.worker.submit([tail] if len(tail) else [], True)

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
        self.panel.action.disconnect(self.action)
        self.panel.reset()
        if hasattr(self.draft.field, "close"):
            self.draft.field.close()
        self.app._live = None

    def _fail(self, reason):
        if not self.active:
            return
        self.cancel()
        if self.app.recorder.recording:
            self.app.cancel_recording()
        else:
            self.app._finish_transcription()
        self.app._dictation_notice("MyWhisper", reason)

    def _screen(self, *texts, final=False):
        decisions = [screen(t, final=final) for t in set(texts) if t]
        if "block" in decisions:
            self._fail("זוהה חשש למידע רגיש. ההכתבה נעצרה ולא נשמרה.")
            return False
        self.held = "hold" in decisions
        if self.held:
            self._cancel_request()
            self._show()
        return not self.held

    def _decoded(self, segment):
        if not self.active:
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
        self.sync_mode()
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
            self.final_deadline = time.monotonic() + 20
        if not self._screen(joined(self.raw), joined(self.parts), joined(self.rendered),
                            segment.reconciled, final=self.final):
            return
        if not self.background and hasattr(self.app, "_sync_fullscreen"):
            self.app._sync_fullscreen()
            if not self.active:
                return
        if not self.background:
            self._poll_target()
        if segment.reconciled and not self.live and not self.draft.frozen and not self.boundary:
            result = corrections.apply(segment.reconciled)
            if not self._screen(result, final=True):
                return
            self.parts = [result]
            self.rendered = [result]
        if self.boundary and segment.end <= self.boundary and not self.draft.detached:
            # A result wholly before a caret move may never appear at the new position.
            if joined(self.rendered) != self.draft.written:
                self.draft.detach()
        self._render()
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
            old = self.draft.written
            self.draft.update(joined(self.rendered))
            if not self.draft.detached and old != self.draft.written:
                self.updates += 1
            self._show()

    def _show(self):
        if self.background:
            return
        if self.held:
            self.panel.show_text("בדיקת פרטיות במחשב", "ממתינים להמשך הדיבור")
        elif self.confirming:
            self.panel.show_text("מעבר לענן בהכתבה הנוכחית",
                                 "לשלוח ל־ChatGPT גם את מה שכבר הכתבת במצב מקומי?",
                                 ("confirm", "decline"))
        elif self.copy_only:
            self.panel.hide()
        elif self.draft.detached or self.draft.insert_only:
            actions = ("resume",) if (not self.stopping and self.draft.pending
                                      and self.draft.can_resume()) else ()
            value = self.draft.pending or ("ממתין להמשך הדיבור" if self.draft.written else "אפשר להתחיל לדבר")
            title = "תמלול חי · ההמשך בחלונית" if self.draft.written else "תמלול חי"
            if self.draft.uncertain:
                title = "תמלול חי · יש לבדוק מה כבר נכתב"
            self.panel.show_text(title, value, actions)
        else:
            self.panel.hide()

    def _enqueue(self, start, stop):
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
        request = self.ticket = Request(start, stop, source, self.draft.revision, self.identity)

        def work():
            try:
                result = self.app.text_editor.edit(source, request.identity[2],
                                                   generation=request.identity[0],
                                                   cancelled=request.cancelled)
            except Exception:
                result = None
            if not request.cancelled.is_set():
                self.edited.emit(request, result)
        threading.Thread(target=work, name="LiveRewrite", daemon=True).start()

    def _edited(self, request, result):
        if not self.active or request is not self.ticket:
            return
        if not self.background and hasattr(self.app, "_sync_fullscreen"):
            self.app._sync_fullscreen()
            if not self.active or request is not self.ticket:
                return
        if self.final_deadline and time.monotonic() >= self.final_deadline:
            self._cancel_request()
            self.app._dictation_notice("MyWhisper", "השכתוב התעכב. נשמר הנוסח הזמין.")
            self._settle()
            return
        self.ticket = None
        self.sync_mode()
        self._poll_target()
        if (request.identity == self.identity and self.permitted and not self.cloud_warning
                and (not result or result.status in ("connection", "timeout", "incomplete"))):
            self.cloud_warning = True
            self.app._dictation_notice("MyWhisper", "השכתוב לא הושלם. הקטע נשאר בתמלול המקומי.")
        if request.identity == self.identity and self.permitted and result:
            if result.status in ("quota", "ineligible", "authorization", "unsupported"):
                self.app.chatgpt.error = result.status
                self.app._set_chatgpt_enabled(False)
                self.sync_mode()
                self.app._dictation_notice("MyWhisper", "העריכה בענן נעצרה. התמלול ממשיך במחשב.")
            elif (result.status in ("edited", "unchanged") and self.draft.revision == request.revision
                  and request.source == joined(self.parts[request.start:request.stop])
                  and not self.held and self._screen(result.text, final=True)):
                values = self.rendered.copy()
                values[request.start:request.stop] = [result.text] + [""]*(request.stop-request.start-1)
                if not self._screen(joined(values), final=True):
                    return
                self.rendered = values
                self._render()
        if not self.active:
            return
        if self.waiting:
            next_range, self.waiting = self.waiting, None
            self._enqueue(*next_range)
        self._settle()

    def _settle(self):
        if self.final and self.ticket:
            if not self.background:
                self.app.ui.set_overlay_state("polishing")
        elif self.final and self.active:
            self._finish()

    def _finish(self):
        text = joined(self.rendered)
        if not self._screen(text, final=True):
            return
        if not self.background:
            self.draft.finish(text)
        self._close()
        try:
            self._save_result(text)
        finally:
            self.app._finish_transcription()

    def _save_result(self, text):
        if text:
            original = joined(self.parts)
            history.add(text, **({"original_text": original, "edit_status": "edited"}
                                 if original != text else {}))
            self.app.ui.notify_transcription()
            if self.config.get("clipboard_history", True) and clips.add_text(text) is not None:
                self.app._clips_changed.emit()
            if self.copy_only and not self.background:
                if self.initial_clip is not None and clipboard_generation() == self.initial_clip:
                    if self.app.ui.copy_to_clipboard(text):
                        self.app._dictation_notice("MyWhisper", "אין שדה פעיל. התמלול הועתק ללוח.")
                        return
                self.app._dictation_notice("MyWhisper", "הלוח נשאר ללא שינוי. אפשר להעתיק מההיסטוריה.")
            elif self.draft.detached and not self.background:
                self.panel.recovery(text, self.draft.pending, self.draft.uncertain)
            elif not self.background:
                log.info("Live field completed: verified_updates=%d", self.updates)
        elif not self.background:
            self.app._dictation_notice("MyWhisper", "לא זוהה דיבור")
