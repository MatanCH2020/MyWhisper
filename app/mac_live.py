"""Accessibility-backed plain text field access, Qt main thread only."""
from live_field import TargetChanged, Snapshot, index, utf16
from macos_system import AX, ax_value, same_destination


class MacField:
    def __init__(self, window):
        if not window or not same_destination(window):
            raise ValueError("no focused field")
        self.window, self.field = window, window.element
        if ax_value(self.field, "AXRole") not in ("AXTextArea", "AXTextField"):
            raise ValueError("unsupported role")
        for name in ("AXSelectedTextRange", "AXSelectedText"):
            error, allowed = AX.AXUIElementIsAttributeSettable(self.field, name, None)
            if error or not allowed:
                raise ValueError("read only")

    def snapshot(self):
        if not same_destination(self.window):
            raise TargetChanged("focus changed")
        text = ax_value(self.field, "AXValue")
        span = ax_value(self.field, "AXSelectedTextRange")
        if span is None or not isinstance(text, str) or len(text) > 60000:
            raise ValueError("incomplete snapshot")
        ok, region = AX.AXValueGetValue(span, AX.kAXValueCFRangeType, None)
        if not ok:
            raise ValueError("range unavailable")
        start, size = region
        return Snapshot(text, index(text, start), index(text, start+size))

    def replace(self, expected, start, end, value):
        if self.snapshot() != expected:
            raise ValueError("field changed")
        span = AX.AXValueCreate(AX.kAXValueCFRangeType,
                                (utf16(expected.text[:start]), utf16(expected.text[start:end])))
        if (AX.AXUIElementSetAttributeValue(self.field, "AXSelectedTextRange", span)
                or self.snapshot() != Snapshot(expected.text, start, end)
                or AX.AXUIElementSetAttributeValue(self.field, "AXSelectedText", value)):
            raise ValueError("edit denied")
