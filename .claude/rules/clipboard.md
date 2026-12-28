---
paths:
  - "app/clips.py"
  - "app/clipwatch.py"
  - "app/clipui.py"
  - "app/winclipboard.py"
  - "app/macos_clipboard.py"
  - "scripts/check_clipboard*.py"
  - "tests/test_clip*.py"
  - "tests/test_unified_history.py"
---

# Clipboard history

A unified picker: `clips.py` records copied text/images and final logical dictations before paste. `history.py` remains separate for corrections/learning. Pausing clipboard capture affects external copies only; disabling `clipboard_history` prevents new picker capture, dictation additions and legacy import. Import existing transcriptions once with preserved dates and exact-text deduplication; persist `unified_history_imported` only after a successful merge. Deletion from the picker does not delete transcription history. Opened with its own hotkey (`clipboard_hotkey`, default `` ctrl+` ``), which lists every clip with search and a full text/image preview; selecting a row previews it, while the copy button, Enter or double-click puts it back on the clipboard for the user to paste themselves (it does **not** auto-paste — that was the explicit product decision).

- **`clipwatch.ClipboardWatcher`** hooks `QClipboard.dataChanged` on the Qt main thread. Three things it must never record, in order of importance:
  1. **Secrets.** Password managers tag their clipboard writes with formats like `ExcludeClipboardContentFromMonitorProcessing` and `Clipboard Viewer Ignore` precisely so history tools skip them. Parse `CanIncludeInClipboardHistory` as a DWORD: exactly 1 allows local capture, 0 or malformed data blocks it. Explicit exclusion markers always win; `CanUploadToCloudClipboard` does not control local history. Honouring `_SECRET_FORMATS` is what separates this from a password logger — `tests/test_clipwatch.py` covers all five markers, and that coverage should not be weakened.
  2. **Our own writes.** `paste_text()` sets the clipboard and then restores it, so `main._worker` calls `clipwatch.suppress()` around it; the logical dictation is already explicitly stored, so capturing display text or clipboard restoration would add echoes. `_use_clip` suppresses too. Suppression is time-boxed, not a counter, because a missed signal would otherwise disable capture forever.
  3. **Anything while paused** — `set_paused()` is user-facing (Settings) and persists via `clipboard_paused`.
- **`clips.py`** is the store (`clips.json` + `clip_images/`). Text is deliberately **uncapped in count** — a long searchable history is the point — but a single entry over `MAX_TEXT_CHARS` (100k) is skipped so one copied log file can't bloat every load, and re-copying an existing string moves it to the top instead of duplicating. Images *are* capped (`MAX_IMAGES`, excluding pinned favourites; identical PNGs are deduplicated by SHA-256), and eviction deletes the PNG. `delete()` returns `(entry, index)` for undo, mirroring `history.py`.
- **`clipui.ClipPicker`** is a draggable/resizable `FramelessWindow` with native window controls and `QSizeGrip`. A `QSplitter` separates content-only rows (three text lines or larger aspect-preserving image previews, with different row heights) from full text/image previews. Fit, zoom, 100% and expanded preview are available; Esc first leaves expanded preview, then closes the picker. Bulk deletion requires explicit Hebrew confirmation. The shortcut hides the picker only when `is_foreground()` is true; a covered/minimized picker returns with `show_for(..., preserve=True)` to retain search, selection and scroll. `platform_support.py` owns pointer-sized Windows activation calls; verify foreground ownership and use bounded retry/taskbar notification on denial, never force always-on-top. Keep geometry within the cursor monitor's available area and secondary actions compact on short windows. Regressions: `test_clipui`, `test_clip_foreground`.

## UI updates (1.14.0)

Type filters, image gallery, paging (100 items), local favourites (`pinned`), delete/undo and capture status live in `clipui.py`. Image metadata may include `name` and `sha256`; old entries remain valid. Pinning never removes user files. File-image decoding runs in the clipboard worker, only for local supported image files up to 40MP; never fetch remote URLs. Picker selection callbacks return False on failure so the window stays open. `AppUI.open_clips` and `copy_to_clipboard` are injected; internal history copies use the suppressed copy path. Navigation indices 0/1/2 remain unchanged; index 3 opens the picker. Native screenshot/privacy verification: close MyWhisper, then run `scripts/check_clipboard_capture.py` (temporary data only). Broader audit evidence is in `docs/system-review-1.14.0.md`.
