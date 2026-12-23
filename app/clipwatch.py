"""Watches the system clipboard and records what the user copies into clips.py.

Runs on the Qt main thread via QClipboard.dataChanged.

Three things it deliberately does NOT record:

1. **Secrets.** Password managers mark their clipboard writes with well-known
   formats (`ExcludeClipboardContentFromMonitorProcessing`, `Clipboard Viewer
   Ignore`, `CanIncludeInClipboardHistory`) precisely so history tools skip
   them. The store also screens unmarked text for recognizable credentials.
2. **Our own writes.** paste.py puts transcriptions on the clipboard and then
   restores the previous value — capturing that would both duplicate the
   transcription history and fill the store with echoes. Windows filters our
   exact clipboard generations. Mac retains short time-based suppression.
3. **Anything, while paused.** `set_paused(True)` stops recording without
   unhooking, for when the user is about to copy something private.
"""
import hashlib
import logging
import sys
import time
import threading
from collections import deque
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import QApplication

from platform_support import IS_MAC
import clips

if sys.platform == "win32":
    from winclipboard import current_sequence
else:
    def current_sequence():
        return None

log = logging.getLogger("clipwatch")

# Clipboard formats that mean "do not put this in clipboard history".
# Matched case-insensitively against the mime type list.
_SECRET_FORMATS = (
    "excludeclipboardcontentfrommonitorprocessing",
    "clipboard viewer ignore",
    "canincludeinclipboardhistory",
    "cancloudsyncclipboard",
    "org.nspasteboard.concealedtype",
)


class ClipboardWatcher(QObject):
    """Records clipboard changes into clips.py. Create after QApplication."""

    _stored = Signal(object, bool)

    def __init__(self, on_change=None, persist_async=True):
        super().__init__()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clipboard") if persist_async else None
        self._stored.connect(self._after_store)
        self._closed = False
        self._store_lock = threading.Lock()
        self._generation = 0
        self._on_change = on_change or (lambda: None)
        self._paused = False
        self._suppress_until = 0.0
        self._sequence_lock = threading.Lock()
        self._own_sequences = deque(maxlen=8)
        self._writing_qt = self._deferred_change = False
        self._last_text = None
        if IS_MAC:
            from macos_clipboard import ClipboardSource
            self._clip = ClipboardSource()
            self._clip.should_capture = lambda: (not self._closed and not self._paused
                                                and time.monotonic() >= self._suppress_until)
        else:
            self._clip = QApplication.clipboard()
        # Never inspect existing clipboard contents on startup. The saved pause
        # preference may not have been applied yet.
        self._clip.dataChanged.connect(self._on_data_changed)

    def close(self):
        if self._closed:
            return
        self._closed = True
        if IS_MAC:
            self._clip.close()
        try:
            self._clip.dataChanged.disconnect(self._on_data_changed)
        except (AttributeError, RuntimeError, TypeError):
            pass
        if self._executor:
            self._executor.shutdown(wait=True)

    def _after_store(self, text, saved):
        if saved:
            self._on_change()
        elif text == self._last_text:
            self._last_text = None

    def _persist(self, operation, text=None):
        generation = self._generation
        def run():
            try:
                with self._store_lock:
                    saved = generation == self._generation and bool(operation())
            except Exception:
                log.exception("Clipboard persistence failed")
                saved = False
            if self._executor:
                self._stored.emit(text, saved)
            else:
                self._after_store(text, saved)
        if self._executor:
            self._executor.submit(run)
        else:
            run()

    def clear_history(self):
        # Discard older queued copies, then clear after any current write finishes.
        # New clipboard events after this user action belong to the next generation.
        with self._store_lock:
            self._generation += 1
            self._last_text = None
            return clips.clear()

    # ---- control ----
    def set_paused(self, paused: bool):
        self._paused = bool(paused)
        self._last_text = None
        log.info("Clipboard capture %s.", "paused" if paused else "resumed")

    def is_paused(self) -> bool:
        return self._paused

    def record_own_sequence(self, sequence):
        """Worker-safe. Do not access Qt or the clipboard under the OS lock."""
        if sequence:
            with self._sequence_lock:
                self._own_sequences.append(sequence)

    def write_qt(self, write):
        """Run a picker write on the GUI thread, including synchronous signals."""
        if IS_MAC:
            self.suppress(2.0)
            write()
            return
        before = current_sequence()
        self._writing_qt = True
        try:
            write()
        finally:
            try:
                after = current_sequence()
                # Qt owns the OS lock internally. Never label an intervening
                # external copy as ours based solely on the time it arrived.
                if (after and after != before and self._clip.ownsClipboard()
                        and current_sequence() == after):
                    self.record_own_sequence(after)
            finally:
                self._writing_qt = False
                if self._deferred_change:
                    self._deferred_change = False
                    self._on_data_changed()

    def suppress(self, seconds: float = 3.0):
        """Time-boxed fallback for Mac pasteboard polling and delayed restore."""
        self._suppress_until = max(self._suppress_until, time.monotonic() + seconds)

    # ---- capture ----
    def _on_data_changed(self):
        if self._closed or self._paused:
            return
        if self._writing_qt:
            self._deferred_change = True
            return
        if time.monotonic() < self._suppress_until:
            # An intervening write means the next identical text can be a new
            # user copy. Do not read even the formats of a suppressed change.
            self._last_text = None
            return
        sequence = current_sequence()

        def unchanged():
            # A concurrent change gets its own signal and its own marker check.
            # A worker can register a write while Qt is reading its formats.
            if sequence is None:
                return True
            if not sequence or current_sequence() != sequence:
                return False
            with self._sequence_lock:
                return sequence not in self._own_sequences

        if not unchanged():
            self._last_text = None
            return

        try:
            md = self._clip.mimeData()
        except Exception:
            log.exception("Could not read the clipboard")
            return
        if md is None:
            return
        if self._is_secret(md) or not unchanged():
            self._last_text = None
            log.info("Clipboard change skipped: sensitive or no longer current.")
            return
        try:
            if md.hasImage():
                # Image formats take precedence over a browser's accompanying URL.
                self._last_text = None
                img = self._clip.image()
                if img is not None and not img.isNull() and unchanged():
                    snapshot = img.copy()
                    self._persist(lambda: clips.add_image(lambda p: snapshot.save(str(p), "PNG")))
                return
            if md.hasUrls():
                paths = [Path(url.toLocalFile()) for url in md.urls()
                         if url.isLocalFile() and not url.host()
                         and not url.toLocalFile().startswith(("//", "\\\\"))]
                paths = [p for p in paths if p.suffix.lower() in
                         (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")]
                if paths:
                    self._last_text = None
                    if not unchanged():
                        return
                    for path in paths:
                        self._persist(lambda path=path: self._import_image(path))
                    return
            text = md.text() if md.hasText() else None
            if text and text.strip() and len(text) <= clips.MAX_TEXT_CHARS and unchanged():
                # Keep only a fingerprint for duplicate notifications. The
                # worker screens the actual text before any clipboard-store I/O.
                fingerprint = hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()
                if fingerprint == self._last_text:
                    return  # same value re-announced; not a new copy
                self._last_text = fingerprint
                self._persist(lambda: clips.add_text(text), fingerprint)
            else:
                self._last_text = None
        except Exception:
            log.exception("Failed to record a clipboard change")

    @staticmethod
    def _is_secret(md) -> bool:
        try:
            for fmt in md.formats():
                name = fmt.lower()
                if "canincludeinclipboardhistory" in name:
                    # Windows DWORD: 1 explicitly allows local history. Absent,
                    # malformed and zero values must not bypass privacy guards.
                    if bytes(md.data(fmt)) != b"\x01\x00\x00\x00":
                        return True
                elif any(marker in name for marker in _SECRET_FORMATS):
                    return True
            return False
        except Exception:
            return True  # unknown sensitivity: do not capture

    @staticmethod
    def _import_image(path):
        """Decode local files off the GUI thread, with a bounded pixel count."""
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        size = reader.size()
        if not size.isValid() or size.width() * size.height() > 40_000_000:
            return None
        img = reader.read()
        if img.isNull():
            return None
        return clips.add_image(lambda p: img.save(str(p), "PNG"), name=path.name)
