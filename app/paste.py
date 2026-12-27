"""Deliver transcribed text by pasting it into the active field (clipboard + Ctrl+V).

The Ctrl+V keystroke is injected with the native Win32 keybd_event API rather
than the `keyboard` library, so pasting works even on machines where that
library's input hooks are blocked by security software.
"""
import ctypes
import time
import logging
from delivery import CLIPBOARD_CHANGED
from winclipboard import WindowsClipboard

log = logging.getLogger("paste")

_user32 = ctypes.windll.user32

_VK_CONTROL, _VK_MENU, _VK_SHIFT = 0x11, 0x12, 0x10
_VK_LWIN, _VK_RWIN, _VK_V = 0x5B, 0x5C, 0x56
_KEYUP = 0x0002
# Modifiers to lift before injecting Ctrl+V: with a hotkey like ctrl+space the
# user may still be holding keys that would otherwise combine with the paste.
_STRAY_MODS = (_VK_CONTROL, _VK_MENU, _VK_SHIFT, _VK_LWIN, _VK_RWIN)


def _key(vk, up=False):
    _user32.keybd_event(vk, 0, _KEYUP if up else 0, 0)


def paste_text(text: str, restore_clipboard: bool = True, restore_delay: float = 0.5,
               *, destination_check=None, on_clipboard_write=None):
    """Copy text to the clipboard and inject Ctrl+V into the focused window.

    If restore_clipboard is True, the user's previous clipboard content is
    restored after restore_delay seconds (raise it in config for apps that are
    slow to consume the paste). Return CLIPBOARD_CHANGED if the sequence
    cannot be verified immediately before injection, or False for a changed
    destination.
    """
    if not text:
        return

    with WindowsClipboard(on_write=on_clipboard_write) as clipboard:
        previous, sequence = clipboard.write_text(text, preserve=restore_clipboard)
        try:
            time.sleep(0.05)
            if destination_check is not None and not destination_check():
                return False
            # A newer copy can arrive after write_text releases OpenClipboard.
            # Never hold that lock across Ctrl+V: the target needs to read it.
            # This check narrows the race, not an atomic paste guarantee.
            if not clipboard.matches_sequence(sequence):
                return CLIPBOARD_CHANGED
            for vk in _STRAY_MODS:
                _key(vk, up=True)
            try:
                _key(_VK_CONTROL)
                _key(_VK_V)
            finally:
                _key(_VK_V, up=True)
                _key(_VK_CONTROL, up=True)
        finally:
            if restore_clipboard and previous is not None:
                time.sleep(max(0.1, float(restore_delay)))
                try:
                    clipboard.restore(previous, sequence)
                except OSError:
                    log.warning("Clipboard restore failed; dictation remains available in history")
    return True
