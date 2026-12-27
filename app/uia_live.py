"""Windows focused text editor. Never click, refocus, paste or submit a form."""
from collections import Counter
import os
import time
from functools import lru_cache, wraps
from live_field import InputBusy, Snapshot, SecureInput, TargetChanged

import ctypes as c
from ctypes import wintypes as w

user = c.WinDLL("user32", use_last_error=True)
user.GetForegroundWindow.restype = w.HWND
user.GetAsyncKeyState.argtypes = [c.c_int]
user.GetAsyncKeyState.restype = c.c_short


class _Keyboard(c.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


class _Mouse(c.Structure):
    _fields_ = [("x", w.LONG), ("y", w.LONG), ("data", w.DWORD),
                ("flags", w.DWORD), ("time", w.DWORD), ("extra", c.c_size_t)]


class _Event(c.Union):
    _fields_ = [("key", _Keyboard), ("mouse", _Mouse)]


class _Input(c.Structure):
    _fields_ = [("kind", w.DWORD), ("event", _Event)]


user.SendInput.argtypes = [w.UINT, c.POINTER(_Input), c.c_int]
user.SendInput.restype = w.UINT


def check_modifiers():
    if any(user.GetAsyncKeyState(v) & 0x8000 for v in (1, 2, 16, 17, 18, 91, 92)):
        raise InputBusy("user is interacting")


def type_range(text, *, deleting):
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("control character")
    raw = text.encode("utf-16-le")
    units = (c.c_ushort*(len(raw)//2)).from_buffer_copy(raw)
    if not units and not deleting:
        return
    events = []
    for unit in units or [0]:
        for flag in (0, 2):
            key = _Keyboard(0 if units else 8, unit, flag | (4 if units else 0), 0, 0)
            events.append(_Input(1, _Event(key=key)))
    check_modifiers()
    if user.SendInput(len(events), (_Input*len(events))(*events), c.sizeof(_Input)) != len(events):
        raise OSError("incomplete input")


@lru_cache(maxsize=1)
def _client():
    import comtypes.client as client
    ui = client.GetModule("UIAutomationCore.dll")
    api = client.CreateObject(ui.CUIAutomation8, interface=ui.IUIAutomation2)
    api.ConnectionTimeout = 300
    api.TransactionTimeout = 250
    return api, ui


def _rid(element):
    identifier = element.GetRuntimeId()
    if not identifier:
        raise ValueError("missing element identity")
    return tuple(identifier)


def _normalize(value):
    return value.replace("\xa0", " ")


def _checked(method):
    # A stale UIA element or unsupported pattern is a normal loss of target.
    @wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except (ValueError, SecureInput):
            raise
        except Exception:
            raise ValueError("editor no longer accessible") from None
    return call


class AccessibleField:
    """Bind the active edit and its document once. Mouse movement is irrelevant."""
    single_line = True

    @_checked
    def __init__(self, window):
        self.window = window
        self.api, ui = _client()
        if not window or user.GetForegroundWindow() != window:
            raise ValueError("inactive window")
        e = self.api.GetFocusedElement()
        if e.CurrentIsPassword:
            raise SecureInput
        if (e.CurrentProcessId == os.getpid() or e.CurrentControlType != ui.UIA_EditControlTypeId
                or not e.CurrentIsEnabled or e.CurrentIsOffscreen or not e.CurrentHasKeyboardFocus):
            raise ValueError("not a focused text edit")
        if e.CurrentClassName in ("TerminalControl", "TermControl", "xterm-helper-textarea"):
            raise ValueError("command surface")
        self.element = e
        self.identity = _rid(e)
        self.chrome = e.CurrentFrameworkId == "Chrome"
        self.whole_draft = self.chrome and "ProseMirror" in e.CurrentClassName.split()
        self._static_text = (self.api.CreatePropertyCondition(
            ui.UIA_ControlTypePropertyId, ui.UIA_TextControlTypeId) if self.whole_draft else None)
        self.document = None
        self.frame = None
        # Electron may reuse the renderer HWND for many conversations.
        walker = self.api.ControlViewWalker
        parent = e
        for _ in range(32):
            parent = walker.GetParentElement(parent)
            if not parent:
                break
            if parent.CurrentControlType == ui.UIA_DocumentControlTypeId and not self.document:
                self.document = parent
                self.docid = _rid(parent)
                self.docname = parent.CurrentName
            if "thread-scroll-container" in parent.CurrentClassName.split():
                self.frame = parent
                self.frameid = _rid(parent)
            if parent.CurrentNativeWindowHandle == window:
                break
        else:
            raise ValueError("no matching top-level window")
        if not parent or parent.CurrentNativeWindowHandle != window:
            raise ValueError("wrong window")
        if self.chrome and not self.document:
            raise ValueError("unidentified document")
        self.value = e.GetCurrentPattern(ui.UIA_ValuePatternId).QueryInterface(ui.IUIAutomationValuePattern)
        self.text = e.GetCurrentPattern(ui.UIA_TextPatternId).QueryInterface(ui.IUIAutomationTextPattern)
        if not self.value or not self.text or self.value.CurrentIsReadOnly:
            raise ValueError("missing writable text range")
        from win_live import editor_style
        self.profile = editor_style(window, bool(self.frame and self.whole_draft))
        self.snapshot()

    def _check(self):
        if user.GetForegroundWindow() != self.window:
            raise TargetChanged("window changed")
        e = self.api.GetFocusedElement()
        if (_rid(e) != self.identity or not e.CurrentHasKeyboardFocus or e.CurrentIsPassword
                or not e.CurrentIsEnabled or self.value.CurrentIsReadOnly):
            raise TargetChanged("field changed")
        if e.CurrentIsOffscreen:
            raise ValueError("editor temporarily unavailable")
        if self.frame:
            # A cached ancestor may still exist after the composer was reparented.
            parent = e
            for _ in range(32):
                parent = self.api.ControlViewWalker.GetParentElement(parent)
                if not parent or parent.CurrentNativeWindowHandle == self.window:
                    raise TargetChanged("missing thread")
                if "thread-scroll-container" in parent.CurrentClassName.split():
                    if _rid(parent) != self.frameid:
                        raise TargetChanged("different thread")
                    break
            else:
                raise TargetChanged("unverified thread")
        if self.document and (_rid(self.document) != self.docid or self.document.CurrentName != self.docname):
            raise TargetChanged("conversation changed")
        if self.frame and self.frame.CurrentIsOffscreen:
            raise ValueError("thread temporarily unavailable")

    def _logical_value(self, visual):
        """Chromium AX can expose inline boxes in visual rather than DOM order.

        Only the single text leaf of the bound ProseMirror editor is an
        independent source of logical order. Do not concatenate rich content,
        strip directional marks, or infer the intended text from a pending write.
        """
        if not (self.whole_draft and visual and any("\u0590" <= ch <= "\u08ff" for ch in visual)):
            return visual
        leaves = self.element.FindAll(4, self._static_text)  # TreeScope_Descendants
        if leaves.Length != 1:
            return visual
        leaf = leaves.GetElement(0)
        logical = _normalize(leaf.CurrentName)
        if logical == visual:
            return visual
        # Reject incomplete trees and races. The exact ordered logical text
        # still has to match the expected snapshot before any edit is allowed.
        if (len(logical) != len(visual) or Counter(logical) != Counter(visual)
                or _normalize(self.value.CurrentValue) != visual
                or _normalize(leaf.CurrentName) != logical):
            raise ValueError("inconsistent text leaf")
        return logical

    @staticmethod
    def _endpoint(visual, logical, offset):
        """Locate the end of a unique run in the AX inline boxes.

        Chromium selects in visual box order, but reports selection offsets
        in document order. A candidate is never proof: read back the full
        logical selection before permitting input.
        """
        if visual == logical:
            return offset
        for width in range(1, min(64, offset) + 1):
            run = logical[offset-width:offset]
            pos = visual.find(run)
            if pos < 0:
                break
            if visual.rfind(run) == pos:
                return pos + width
        raise ValueError("ambiguous inline box")

    def _selection(self, doc, visual, expected, start, end):
        if visual != expected and self._logical_value(visual) != expected:
            raise TargetChanged("text changed before selection")
        a, b = sorted(self._endpoint(visual, expected, pos) for pos in (start, end))
        sel = doc.Clone()
        if not (a == 0 and b == len(visual)):
            sel.MoveEndpointByRange(1, sel, 0)
            sel.MoveEndpointByUnit(1, 0, b)
            sel.MoveEndpointByUnit(0, 0, a)
        if _normalize(sel.GetText(-1)) != visual[a:b]:
            raise ValueError("range units do not match")
        return sel

    def _replace_owned(self, expected, value):
        # Selecting the entire visually reordered range can select only a
        # single character. ValuePattern is safe here only because the entire
        # plain draft belongs to this recording. Never include a user prefix.
        check_modifiers()
        if self.snapshot() != expected:
            raise TargetChanged("draft changed")
        self.value.SetValue(value)
        until = time.monotonic() + .25
        while True:
            try:
                current = self.snapshot()
            except (TargetChanged, SecureInput):
                raise
            except ValueError:
                # The value and static text leaf can refresh on separate ticks.
                current = None
            if current and current.text == value:
                break
            if (current and current != expected) or time.monotonic() >= until:
                raise ValueError("value not confirmed")
            time.sleep(.01)
        if current == Snapshot(value, 0, 0) and value:
            doc = self.text.DocumentRange
            visual = _normalize(doc.GetText(16001))
            caret = self._selection(doc, visual, value, len(value), len(value))
            try:
                check_modifiers()
            except InputBusy:
                # SetValue has already run. Only readback can settle this write.
                raise ValueError("caret placement interrupted") from None
            if self.snapshot() != current:
                raise TargetChanged("caret moved")
            caret.Select()
        self._wait_for(Snapshot(value, len(value), len(value)))

    @_checked
    def snapshot(self):
        self._check()
        doc = self.text.DocumentRange
        value = _normalize(doc.GetText(16001))
        if len(value) > 16000 or value != _normalize(self.value.CurrentValue):
            raise ValueError("inconsistent editor state")
        ranges = self.text.GetSelection()
        if ranges.Length != 1:
            raise ValueError("missing selection")
        selected = ranges.GetElement(0)
        left = doc.Clone()
        left.MoveEndpointByRange(1, selected, 0)
        prefix = _normalize(left.GetText(-1))
        middle = _normalize(selected.GetText(-1))
        if not value.startswith(prefix + middle):
            raise ValueError("ambiguous caret")
        if self.chrome and value.endswith("\n") and len(prefix + middle) < len(value):
            # Chromium may expose the terminal break of a paragraph.
            value = value[:-1]
        logical = self._logical_value(value)
        start, end = len(prefix), len(prefix) + len(middle)
        # Prefix and selection lengths reflect the document offsets even
        # where Chromium exposes a different ordering for their contents.
        # A collapsed caret after the entire text is unambiguous, even
        # when a supplementary character uses two UTF-16 units in the middle.
        at_end = start == end == len(logical)
        if end > len(logical) or (not at_end and logical != value and any(ord(ch) > 0xffff for ch in logical)):
            raise ValueError("ambiguous bidi offsets")
        return Snapshot(logical, start, end)

    def _wait_for(self, expected, *, selection=False):
        until = time.monotonic() + .21
        while True:
            try:
                if self.snapshot() == expected:
                    return
            except ValueError:
                self._check()
            if time.monotonic() >= until:
                raise ValueError("unconfirmed selection" if selection else "unconfirmed input")
            time.sleep(.008)

    @_checked
    def replace(self, expected, start, end, value):
        if (not 0 <= start <= end <= len(expected.text)
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
            raise ValueError("unsafe range")
        try:
            check_modifiers()
            if self.snapshot() != expected:
                raise TargetChanged("editor changed before selection")
        except (TargetChanged, SecureInput):
            raise
        except ValueError:
            # Safe only before changing selection or sending any key.
            raise InputBusy from None
        if (start, end) != (expected.start, expected.end):
            # Chromium can report a correct range on a cloned caret but ignore
            # Select on that clone. Build a fresh forward range from the document.
            doc = self.text.DocumentRange
            visual = _normalize(doc.GetText(16001))
            try:
                if (self.whole_draft and start == 0 and end == len(expected.text)
                        and expected.start == expected.end == end
                        and self._logical_value(visual) == expected.text):
                    # A correction often replaces the very first word. Avoid
                    # posting a selection followed by a second input operation
                    # if one verified plain text leaf is the entire owned draft.
                    leaves = self.element.FindAll(4, self._static_text)
                    owned = (leaves.Length == 1
                             and _normalize(leaves.GetElement(0).CurrentName) == expected.text)
                else:
                    owned = False
                if not owned:
                    sel = self._selection(doc, visual, expected.text, start, end)
            except TargetChanged:
                raise
            except ValueError:
                # No selection or input has been posted yet.
                raise InputBusy from None
            if owned:
                return self._replace_owned(expected, value)
            sel.Select()
            # AX selection is posted to the renderer. Polling synchronously
            # immediately afterwards can return the old cached caret for a turn.
            time.sleep(.055)
            self._wait_for(Snapshot(expected.text, start, end), selection=True)
        if self.snapshot() != Snapshot(expected.text, start, end):
            raise ValueError("caret changed before input")
        if user.GetForegroundWindow() != self.window:
            raise TargetChanged("focus lost")
        try:
            type_range(value, deleting=end > start)
        except InputBusy:
            if (start, end) != (expected.start, expected.end):
                # A selection was posted. Never treat this as an unsent append.
                raise ValueError("interrupted selection") from None
            raise
        pos = start + len(value)
        target = expected.text[:start] + value + expected.text[end:]
        self._wait_for(Snapshot(target, pos, pos))
