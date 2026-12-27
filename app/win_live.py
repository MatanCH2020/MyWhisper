"""Targeted range edits for bounded native edit controls. Never type into foreground."""
import ctypes as c
from ctypes import wintypes as w

from delivery import foreground_window
from live_field import TargetChanged, Snapshot, index, utf16

user = c.WinDLL("user32", use_last_error=True)


class GUIInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", w.HWND),
                ("focus", w.HWND), ("capture", w.HWND), ("menu", w.HWND),
                ("move", w.HWND), ("caret", w.HWND), ("rect", w.RECT)]


user.GetGUIThreadInfo.argtypes = [w.DWORD, c.POINTER(GUIInfo)]
user.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
user.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
user.GetWindowLongW.argtypes = [w.HWND, c.c_int]
user.SendMessageTimeoutW.argtypes = [w.HWND, w.UINT, c.c_size_t, c.c_ssize_t,
                                     w.UINT, w.UINT, c.POINTER(c.c_size_t)]
user.SendMessageTimeoutW.restype = c.c_ssize_t


def focus(window):
    info = GUIInfo(size=c.sizeof(GUIInfo))
    thread = user.GetWindowThreadProcessId(window, None)
    if (not thread or not user.GetGUIThreadInfo(thread, c.byref(info))
            or not info.focus or info.active != window or foreground_window() != window):
        raise ValueError("focus lost")
    return info


class ProtectedField(ValueError):
    pass


def executable_name(window):
    """Local classification only. Never persist or forward executable paths."""
    pid = w.DWORD()
    user.GetWindowThreadProcessId(window, c.byref(pid))
    kernel = c.WinDLL("kernel32")
    kernel.OpenProcess.restype = w.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid.value)
    if handle:
        try:
            size = w.DWORD(1024)
            name = c.create_unicode_buffer(size.value)
            if kernel.QueryFullProcessImageNameW(handle, 0, name, c.byref(size)):
                import os
                return os.path.basename(name.value).lower()
        finally:
            kernel.CloseHandle(handle)
    return ""


def editor_style(window, thread_editor=False):
    from live_privacy import target_style
    return target_style(executable_name(window), thread_editor=thread_editor)


class WinField:
    single_line = True

    def __init__(self, window):
        self.window = window
        self.hwnd = focus(window).focus
        self.thread = user.GetWindowThreadProcessId(self.hwnd, None)
        self.profile = editor_style(window)
        self.title = None
        self._check()

    def _check(self):
        name = c.create_unicode_buffer(128)
        user.GetClassNameW(self.hwnd, name, len(name))
        kind = name.value.lower()
        style = user.GetWindowLongW(self.hwnd, -16)
        if style & 0x20 and ("edit" in kind):
            raise ProtectedField("secure input")
        if (focus(self.window).focus != self.hwnd or not style or style & 0x800
                or user.GetWindowThreadProcessId(self.hwnd, None) != self.thread
                or not (kind in ("edit", "richedit20w", "richedit50w", "richeditd2dpt")
                        or kind.startswith("windowsforms10.edit."))):
            raise ValueError("unverified editor")
        if self.window != self.hwnd:
            # A tab switch can reuse a child HWND. Ignore the standard dirty marker.
            title = c.create_unicode_buffer(1024)
            user.GetWindowTextW(self.window, title, len(title))
            current = title.value.lstrip("*")
            if self.title is not None and self.title != current:
                raise TargetChanged("document changed")
            self.title = current
        self.rich = kind.startswith("richedit")

    def _call(self, message, a=0, b=0):
        result = c.c_size_t()
        if not user.SendMessageTimeoutW(self.hwnd, message, a, b, 0x23, 75, c.byref(result)):
            raise OSError("editor unavailable")
        return result.value

    def _selection(self):
        start, end = w.DWORD(), w.DWORD()
        self._call(0xB0, c.addressof(start), c.addressof(end))  # EM_GETSEL
        return start.value, end.value

    def snapshot(self):
        self._check()
        length = self._call(14)
        if length > 60000:
            raise ValueError("large document")
        buf = c.create_unicode_buffer(length + 1)
        if self._call(13, length+1, c.addressof(buf)) != length:
            raise ValueError("document changed")
        text = buf.value
        # RichEdit selection offsets for CRLF vary across controls.
        if self.rich and "\n" in text:
            raise ValueError("multi-paragraph rich text")
        start, end = self._selection()
        return Snapshot(text, index(text, start), index(text, end))

    def replace(self, expected, start, end, value):
        if "\n" in value or "\r" in value or "\0" in value or self.snapshot() != expected:
            raise ValueError("unverified replacement")
        a, b = utf16(expected.text[:start]), utf16(expected.text[:end])
        if (a, b) != (utf16(expected.text[:expected.start]), utf16(expected.text[:expected.end])):
            self._call(0xB1, a, b)  # EM_SETSEL
        if self.snapshot() != Snapshot(expected.text, start, end):
            raise ValueError("selection changed")
        buf = c.create_unicode_buffer(value)
        self._call(0xC2, 1, c.addressof(buf))  # EM_REPLACESEL, undoable
