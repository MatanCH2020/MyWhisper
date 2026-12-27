"""Per-recording text ownership. Operates on the GUI thread only."""
from dataclasses import dataclass
import sys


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


class Draft:
    """One active insertion plus older verified spans, tracked independently of history."""
    def __init__(self, field, guard, display=lambda s: s):
        self.field, self.guard, self.display = field, guard, display
        self.expected = self.read()
        self.spans = []
        self.written = self.frozen = self.pending = ""
        self.revision = 0
        self.detached = not self.expected or self.expected.start != self.expected.end
        self.insert_only = bool(not self.detached and getattr(self.field, "insert_only", False))
        self.uncertain = False
        self.manual = False
        self.anchor = self.expected.start if self.expected else 0
        self.visible = ""

    def read(self, *, returning=False):
        try:
            if returning and hasattr(self.field, "return_snapshot"):
                return self.field.return_snapshot()
            return self.field.snapshot() if self.field else None
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
            return None

    def _freeze(self):
        if self.visible:
            self.spans.append((self.anchor, self.visible))
        self.frozen = self.written
        self.visible = ""
        self.revision += 1

    def detach(self):
        if not self.detached:
            self._freeze()
            self.detached = True

    def poll(self):
        if self.detached:
            return
        if not self.guard.unchanged():
            self.detach()
            return
        snap = self.read()
        if snap is None or snap.start != snap.end:
            self.detach()
            return
        if snap == self.expected:
            return
        if self.insert_only:
            self.detach()
            return
        self._freeze()
        if snap.text != self.expected.text:
            self.manual = True
            lo, old, new = difference(self.expected.text, snap.text)
            # An intersecting span loses its ownership. The user's edit wins.
            kept = []
            for pos, text in self.spans:
                if pos + len(text) <= lo:
                    kept.append((pos, text))
                elif pos >= old:
                    kept.append((pos + new-old, text))
            self.spans = kept
        self.expected = snap
        self.anchor = snap.start

    def _replace(self, start, end, value):
        old = self.expected
        target = old.text[:start] + value + old.text[end:]
        if not self.guard.unchanged() or self.read() != old:
            return False
        try:
            self.field.replace(old, start, end, value)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
            self.uncertain = True
            return False
        snap = self.read()
        if not snap or snap.text != target or snap.start != snap.end or snap.end != start+len(value):
            self.uncertain = True
            return False
        self.expected = snap
        return True

    def update(self, text):
        self.poll()
        if self.insert_only:
            self.pending = text
            return
        if not self.detached:
            suffix = new_words(self.frozen, text)
            if suffix is None:
                self.detach()
                self.uncertain = True
                self.pending = text
                return
            value = self.display(suffix)
            right = self.anchor + len(self.visible)
            around = self.expected.text[:self.anchor] + self.expected.text[right:]
            value = spaced(around, self.anchor, value)
            if value == self.visible:
                self.written = text
                return
            lo, _, _ = difference(self.visible, value)
            # ProseMirror can reject partial range selection during composition.
            # Only expand a correction when this entire draft belongs to us.
            if (getattr(self.field, "whole_draft", False) and lo < len(self.visible)
                    and self.anchor == 0 and self.visible == self.expected.text and not self.manual):
                lo = 0
            # Replace the changed suffix so the caret stays at the dictation end.
            if self._replace(self.anchor+lo, right, value[lo:]):
                delta = len(value) - len(self.visible)
                self.spans = [(p+delta if p >= right else p, v) for p, v in self.spans
                              if not p < self.anchor < p + len(v)]
                self.visible, self.written = value, text
                return
            self.detach()
        self.pending = new_words(self.written, text)
        if self.pending is None:
            self.uncertain = True
            self.pending = text

    def finish(self, text):
        """A field that cannot revise an insertion gets exactly one final write."""
        if not self.insert_only or self.detached or not text:
            return
        self.poll()
        if self.detached:
            return
        self.insert_only = False
        self.update(text)
        if not self.detached:
            self.pending = ""

    def can_resume(self):
        return bool(self.detached and not self.uncertain and self.expected
                    and self.expected.start == self.expected.end and self.read(returning=True) == self.expected)

    def resume(self, text):
        if not self.can_resume():
            return False
        if hasattr(self.field, "rearm"):
            try:
                if self.field.rearm() != self.expected:
                    return False
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                return False
        self.anchor = self.expected.start
        self.insert_only = bool(getattr(self.field, "insert_only", False))
        self.detached = False
        self.pending = ""
        self.revision += 1
        self.update(text)
        return not self.detached

    def cancel(self):
        self.poll()
        if self.detached:
            return
        self._freeze()
        for pos, value in sorted(self.spans, reverse=True):
            if self.expected.text[pos:pos+len(value)] != value:
                return
            if not self._replace(pos, pos+len(value), ""):
                return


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
            from win_live import ProtectedField, WinField
            try:
                return WinField(guard.window)
            except ProtectedField:
                raise SecureInput from None
            except ValueError:
                from uia_live import AccessibleField
                try:
                    field = AccessibleField(guard.window)
                    if field.chrome and field.document and field.frame:
                        guard.verified_accessible_edit = True
                    return field
                except ValueError:
                    from browser_live import BrowserField
                    return BrowserField()
        if sys.platform == "darwin":
            from mac_live import MacField
            return MacField(guard.window)
    except (ValueError, OSError, RuntimeError, TypeError, AttributeError, KeyError):
        pass
    return None
