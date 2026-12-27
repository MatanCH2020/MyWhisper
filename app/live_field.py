"""Per-recording text ownership. Operates on the GUI thread only."""
from dataclasses import dataclass
import sys
import time


@dataclass(frozen=True)
class Snapshot:
    text: str
    start: int
    end: int


def difference(a, b):
    """Indices for the smallest contiguous replacement a -> b."""
    lo = 0
    while lo < min(len(a), len(b)) and a[lo] == b[lo]:
        lo += 1
    tail = 0
    while tail < min(len(a), len(b)) - lo and a[-1-tail] == b[-1-tail]:
        tail += 1
    return lo, len(a)-tail, len(b)-tail


def new_words(previous, current):
    """Never replay a frozen prefix after a user edit or a focus change."""
    if not previous or current == previous or current.startswith(previous + " "):
        return current[len(previous):].lstrip()
    # Never infer a boundary by word count after a rewrite. Even a short
    # rephrasing could place old words at the new caret or omit new ones.
    return None


def utf16(text):
    return len(text.encode("utf-16-le")) // 2


def index(text, units):
    data = text.encode("utf-16-le")
    if not 0 <= units * 2 <= len(data):
        raise ValueError("stale selection")
    return len(data[:units*2].decode("utf-16-le"))


def spaced(text, pos, value):
    if not value:
        return ""
    if pos and not text[pos-1].isspace() and text[pos-1] not in "([{" and value[0] not in ".,!?;:)״":
        value = " " + value
    if pos < len(text) and not text[pos].isspace() and text[pos] not in ".,!?:;)]}":
        value += " "
    return value


class InputBusy(ValueError):
    """No input or selection was sent. Retry only at the identical caret."""


class TargetChanged(ValueError):
    """Positive evidence of a different editor, not a transient read error."""


class Draft:
    """One recording. A pending write may only be acknowledged, never replayed."""

    def __init__(self, field, guard, display=lambda s: s):
        self.field, self.guard, self.display = field, guard, display
        self.detached = self.uncertain = self.manual = self.selecting = False
        self.reason = ""
        self.revision = self.updates = 0
        self.spans = []
        self.written = self.frozen = self.pending = self.visible = ""
        self.deadline = self.inflight = self.busy_until = None
        self.insert_only = bool(getattr(field, "insert_only", False))
        self.expected = self.read()
        self.anchor = self.expected.start if self.expected else 0
        if not self.expected:
            self.detach("missing" if field is None else "unverified")
        elif self.expected.start != self.expected.end:
            self.selecting = True

    @property
    def paused(self):
        return self.selecting or self.deadline is not None

    def _lost_target(self, exc):
        # Exceptions can include user content. Only classify known checks.
        detail = exc.args[0] if exc.args and type(exc.args[0]) is str else None
        self.blocked_by = detail.replace(" ", "_") if detail in (
            "window changed", "field changed", "missing thread", "different thread",
            "unverified thread", "conversation changed", "text changed before selection",
            "draft changed", "caret moved", "editor changed before selection",
            "focus lost", "document changed", "focus changed") else "field"
        self.detach()

    def read(self):
        try:
            return self.field.snapshot() if self.field else None
        except (TargetChanged, SecureInput) as exc:
            self._lost_target(exc)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
            return None

    def _freeze(self):
        if self.visible:
            self.spans.append((self.anchor, self.visible))
        self.frozen = self.written
        self.visible = ""
        self.revision += 1

    def detach(self, reason="target"):
        if not self.detached:
            self.uncertain |= self.inflight is not None
            self.reason = reason
            self.detached = True
            self.deadline = None
            self.selecting = False
            self._freeze()

    def _pause(self):
        if not self.detached and self.deadline is None:
            self.deadline = time.monotonic() + (1.5 if self.inflight else .65)

    def _ack(self, snap):
        _, value, text = self.inflight
        right = self.anchor + len(self.visible)
        delta = len(value) - len(self.visible)
        moved = []
        for pos, span in self.spans:
            if pos < self.anchor < pos + len(span):
                # A new caret can split an older owned span in two. Keep both
                # sides for Esc, never absorb the intervening text.
                cut = self.anchor - pos
                moved.extend(((pos, span[:cut]), (self.anchor + len(value), span[cut:])))
            else:
                moved.append((pos+delta if pos >= right else pos, span))
        self.spans = moved
        self.expected, self.visible, self.written = snap, value, text
        self.inflight = self.deadline = None
        self.pending = ""
        self.updates += 1

    def poll(self):
        if self.detached:
            return
        if not self.guard.unchanged():
            self.detach()
            return
        snap = self.read()
        if self.detached or not self.guard.unchanged():
            self.detach()
            return
        if self.inflight and snap == self.inflight[0]:
            self._ack(snap)
            return
        if self.busy_until is not None and time.monotonic() >= self.busy_until:
            self.detach("input_busy")
            return
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.detach("ack_timeout" if self.inflight else "read_timeout")
            return
        if not snap or self.inflight:
            self._pause()
            return
        if self.deadline and snap != self.expected:
            self.detach("range_changed")
            return
        self.deadline = None
        if snap.start != snap.end:
            if not self.selecting:
                self.selecting = True
                self.revision += 1
            return
        if snap == self.expected and not self.selecting:
            return
        selected = self.selecting
        self.selecting = False
        if self.insert_only and (not selected or snap.text != self.expected.text):
            self.detach("range_changed")
            return
        self._freeze()
        if snap.text != self.expected.text:
            self.manual = True
            lo, old, new = difference(self.expected.text, snap.text)
            kept = []
            for pos, text in self.spans:
                if pos + len(text) <= lo:
                    kept.append((pos, text))
                elif pos >= old:
                    kept.append((pos + new-old, text))
            self.spans = kept
        self.expected = snap
        self.anchor = snap.start

    def _defer_input(self):
        # The first read may work while a second preflight read or Ctrl+Space
        # temporarily blocks input. Never restart the budget on each good read.
        if not self.detached:
            if self.busy_until is None:
                self.busy_until = time.monotonic() + 1.5
            self.deadline = self.busy_until
        return False

    def _send(self, start, end, value):
        old = self.expected
        if not self.guard.unchanged() or self.read() != old or self.detached or not self.guard.unchanged():
            return self._defer_input()
        try:
            self.field.replace(old, start, end, value)
        except InputBusy:
            return self._defer_input()
        except (TargetChanged, SecureInput) as exc:
            self._lost_target(exc)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
            # Even an exception can follow a successful input operation.
            pass
        self.busy_until = None
        return True

    def update(self, text):
        self.poll()
        self.pending = ""
        if self.detached or self.paused or self.insert_only:
            suffix = new_words(self.written, text)
            if self.detached and suffix is None:
                self.uncertain = True
            if not self.uncertain and not self.inflight:
                self.pending = suffix or ""
            return
        suffix = new_words(self.frozen, text)
        if suffix is None:
            self.uncertain = True
            self.detach("unknown_boundary")
            return
        right = self.anchor + len(self.visible)
        around = self.expected.text[:self.anchor] + self.expected.text[right:]
        value = spaced(around, self.anchor, self.display(suffix))
        if value == self.visible:
            self.busy_until = None
            self.written = text
            return
        lo, _, _ = difference(self.visible, value)
        if (getattr(self.field, "whole_draft", False) and lo < len(self.visible)
                and self.anchor == 0 and self.visible == self.expected.text and not self.manual):
            lo = 0
        pos = self.anchor + len(value)
        target = Snapshot(around[:self.anchor] + value + around[self.anchor:], pos, pos)
        if self._send(self.anchor+lo, right, value[lo:]):
            self.inflight = (target, value, text)
            self.uncertain |= self.detached
            self.poll()

    def finish(self, text):
        if self.insert_only and not self.detached and text:
            self.poll()
            if not self.detached and not self.paused:
                self.insert_only = False
                self.update(text)

    def cancel(self):
        self.poll()
        if self.detached or self.paused:
            return
        self._freeze()
        for pos, value in sorted(self.spans, reverse=True):
            old = self.expected.text
            if old[pos:pos+len(value)] != value or not self._send(pos, pos+len(value), ""):
                return
            snap = self.read()
            if snap != Snapshot(old[:pos]+old[pos+len(value):], pos, pos):
                return
            self.expected = snap


class SecureInput(Exception):
    """The destination specifically identifies itself as a password field."""


def current_field(guard):
    probing = hasattr(guard, "probing_edit")
    if probing:
        guard.probing_edit = True
    try:
        return _locate_field(guard)
    finally:
        if probing:
            guard.probing_edit = False
            if guard.pending_name_change and not guard.verified_accessible_edit:
                guard.changed.set()


def _locate_field(guard):
    try:
        if sys.platform == "win32":
            from win_live import ProtectedField, WinField, executable_name
            try:
                return WinField(guard.window)
            except ProtectedField:
                raise SecureInput from None
            except ValueError:
                from uia_live import AccessibleField
                from browser_live import BrowserField
                # An explicitly paired, focused browser document has stronger
                # navigation checks and can supply a site category locally.
                if executable_name(guard.window) in ("chrome.exe", "msedge.exe"):
                    try:
                        return BrowserField()
                    except (ValueError, OSError, KeyError, TypeError, RuntimeError):
                        pass
                try:
                    field = AccessibleField(guard.window)
                    if field.chrome and field.document and field.frame:
                        guard.verified_accessible_edit = True
                    return field
                except ValueError:
                    return None
        if sys.platform == "darwin":
            from mac_live import MacField
            if getattr(guard, "secure", False):
                raise SecureInput
            return MacField(guard.window)
    except (ValueError, OSError, RuntimeError, TypeError, AttributeError, KeyError):
        pass
    return None
