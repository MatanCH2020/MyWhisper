"""Track destination changes without collecting text or taking focus."""
import ctypes
from ctypes import wintypes
import threading


CLIPBOARD_CHANGED = object()
# Win32 holds a raw function pointer, which does not keep the ctypes thunk
# alive. Pin it until successful unhook, even if a session loses its owner.
_LIVE_GUARDS = set()
_FOREGROUND = 3
_FOCUS = 0x8005
_SELECTION = 0x8006
_NAME_CHANGE = 0x800C
_PARENT_CHANGE = 0x800F
_DOCUMENT_LOAD = 0x0105  # EVENT_OBJECT_DOCUMENTLOADCOMPLETE (IA2)
_WIN_EVENT = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
    wintypes.LONG, wintypes.DWORD, wintypes.DWORD)


class _ThreadInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("active", wintypes.HWND), ("focus", wintypes.HWND),
                ("capture", wintypes.HWND), ("menu", wintypes.HWND),
                ("move", wintypes.HWND), ("caret", wintypes.HWND),
                ("rect", wintypes.RECT)]


def foreground_window():
    try:
        user = ctypes.WinDLL("user32")
        user.GetForegroundWindow.restype = wintypes.HWND
        return user.GetForegroundWindow() or 0
    except (AttributeError, OSError):
        return 0


def same_destination(destination):
    return bool(destination) and foreground_window() == destination


def _focus(user, window):
    """Thread and focused child HWND. Never read the window title or editor."""
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.c_void_p)
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.GetGUIThreadInfo.argtypes = (wintypes.DWORD, ctypes.POINTER(_ThreadInfo))
    user.GetGUIThreadInfo.restype = wintypes.BOOL
    thread = user.GetWindowThreadProcessId(window, None)
    info = _ThreadInfo(cbSize=ctypes.sizeof(_ThreadInfo))
    if (thread and user.GetGUIThreadInfo(thread, ctypes.byref(info))
            and info.active == window and info.focus and not info.menu):
        return thread, info.focus
    return None


class DestinationGuard:
    """Start and unhook on Qt's thread. The worker can re-check focus directly.

    A reused widget may keep its HWND. Invalidate on accessibility focus,
    selection, document or name changes too, including switch-away-and-back.
    These signals cannot certify a recipient in an app hiding its navigation.
    """
    def __init__(self):
        self.window = foreground_window()
        self.changed = threading.Event()
        self._hooks = []
        self._callback = None
        self.verified_accessible_edit = False
        self.probing_edit = False
        self.pending_name_change = False
        self.blocked_by = None
        self._identity = None
        self._user = None

    def _observe(self, hook, event, hwnd, obj, child, thread, timestamp):
        if self.changed.is_set():
            return
        # Never let an exception cross a native callback boundary.
        try:
            if event == _FOREGROUND:
                if hwnd == self.window:
                    return
            elif (event == _NAME_CHANGE and (self.verified_accessible_edit or self.probing_edit)
                  and obj == -4 and child and hwnd and hwnd != self.window
                  and self._identity and (hwnd == self._identity[1] or self._user.IsChild(self.window, hwnd))):
                # Chromium publishes accessible-name updates for unrelated
                # descendants (including sibling renderers), e.g. streaming status.
                # The live editor rechecks document title, frame and editor ID.
                self.pending_name_change = True
                return
            elif (event != _DOCUMENT_LOAD and hwnd and hwnd not in (self.window, self._identity[1])
                  and not self._user.IsChild(self.window, hwnd)):
                return
            # Only record the event category, never window IDs, names or content.
            scope = ("window" if hwnd == self.window else
                     "editor" if hwnd == self._identity[1] else "other")
            self.blocked_by = f"event_{event:x}_{scope}" + ("_child" if obj == -4 and child else "")
        except Exception:
            self.blocked_by = "callback"
        self.changed.set()

    def start(self):
        if not self.window or self._hooks:
            self.changed.set()
            return self
        try:
            self._user = user = ctypes.WinDLL("user32")
            self._identity = _focus(user, self.window)
            if not self._identity:
                self.changed.set()
                return self
            thread, _ = self._identity
            user.IsChild.argtypes = (wintypes.HWND, wintypes.HWND)
            user.IsChild.restype = wintypes.BOOL
            user.SetWinEventHook.argtypes = (wintypes.DWORD, wintypes.DWORD,
                                            wintypes.HANDLE, _WIN_EVENT,
                                            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD)
            user.SetWinEventHook.restype = wintypes.HANDLE
            self._callback = _WIN_EVENT(self._observe)
            # Keep global events limited to foreground. All other subscriptions
            # target only the editor's GUI thread for this single recording.
            for lo, hi, tid in ((_FOREGROUND, _FOREGROUND, 0),
                                (_FOCUS, _SELECTION + 3, thread),
                                (_NAME_CHANGE, _NAME_CHANGE, thread),
                                (_PARENT_CHANGE, _PARENT_CHANGE, thread),
                                (_DOCUMENT_LOAD, _DOCUMENT_LOAD, thread)):
                handle = user.SetWinEventHook(lo, hi, None, self._callback, 0, tid, 0)
                if not handle:
                    self.changed.set()
                    self.close()
                    break
                _LIVE_GUARDS.add(self)
                self._hooks.append(handle)
            if not self.unchanged():
                self.changed.set()
        except (AttributeError, OSError, ctypes.ArgumentError):
            self.changed.set()
            self.close()
        return self

    def unchanged(self):
        try:
            return (bool(self._hooks) and same_destination(self.window)
                    and _focus(self._user, self.window) == self._identity
                    and not self.changed.is_set())
        except (AttributeError, OSError, ctypes.ArgumentError):
            return False

    def close(self):
        self.changed.set()
        if self._hooks:
            self._user.UnhookWinEvent.argtypes = [wintypes.HANDLE]
            self._user.UnhookWinEvent.restype = wintypes.BOOL
            for handle in self._hooks[:]:
                if self._user.UnhookWinEvent(handle):
                    self._hooks.remove(handle)
        if not self._hooks:
            _LIVE_GUARDS.discard(self)
            self._callback = None
