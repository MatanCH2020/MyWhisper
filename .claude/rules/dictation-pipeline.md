---
paths:
  - "app/main.py"
  - "app/recorder.py"
  - "app/transcriber.py"
  - "app/mlx_transcriber.py"
  - "app/local_vad.py"
  - "app/hotkey.py"
  - "app/paste.py"
  - "app/delivery.py"
  - "app/fullscreen.py"
  - "app/platform_support.py"
  - "app/model_download.py"
  - "scripts/run_mywishper.vbs"
  - "scripts/check_dictation_delivery.py"
  - "scripts/check_fullscreen_pause.py"
  - "tests/test_dictation.py"
  - "tests/test_transcriber.py"
  - "tests/test_delivery_guard.py"
  - "tests/test_fullscreen_pause.py"
---

# Dictation pipeline, capture and delivery

`app/main.py` is the orchestrator. `Mywishper` wires the components and runs a toggle-based state machine driven by the global hotkey:

1. `HotkeyManager` (`hotkey.py`) registers a global hotkey via the native Win32 `RegisterHotKey` API (not the `keyboard` lib, whose low-level hook is silently blocked by security software on some machines). WM_HOTKEY messages are caught on the Qt main thread via a `QAbstractNativeEventFilter` bound to a hidden host window (`_ensure_host`), de-duplicated (Qt delivers each message to filters twice), and routed to `Mywishper.toggle` (idle → recording → transcribing → idle). `rebind()` re-registers live from the settings UI; `TempHotkey` registers Esc only while recording. The toggle callback runs on the GUI thread, so the max-record cap uses a `QTimer` (not `threading.Timer`). The routing is id-keyed, so **several hotkeys coexist** — `main` registers a second `HotkeyManager` for the clipboard picker (`clipboard_hotkey`), and a failure there is non-fatal so dictation keeps working. `_KEYS` maps punctuation to layout-independent OEM virtual-key codes (`` ` `` → `VK_OEM_3`); `ui._qt_key_name` must stay in sync with it or the settings key-capture will produce combos the parser rejects.
2. First press: `Recorder.start()` (`recorder.py`, `sounddevice`) captures mic audio; start beep; tray + overlay turn red. UI/tray updates from the hotkey/worker threads are marshaled to the Qt main thread via signals.
3. Second press: `Recorder.stop()` returns samples; transcription runs on a worker thread (`_worker`) so the UI stays responsive.
4. `Transcriber.transcribe()` (`transcriber.py`) runs `faster-whisper` on GPU (`cuda`/`float16`, falls back to CPU/`int8`; CPU uses `beam_size_cpu` greedy for speed). `_prompt_inputs()` merges `hotwords=corrections.bias_terms()` and `glossary=corrections.english_terms()` into one deduplicated vocabulary channel, prioritizing newest English terms when `glossary_prompt` is enabled. The loaded model's tokenizer bounds `initial_prompt` to 16 tokens and vocabulary to 96, within a shared 112-token ceiling. Never duplicate the glossary into both channels: this caused spoken English to disappear in 1.13.1. Use `task=transcribe`, explicit configured language (ivrit.ai's language detection is degraded) and `condition_on_previous_text=False`. The model loads lazily (`load`/`ensure_loaded`) and can be freed (`unload`) — `main._resource_poll` (a 1s GUI-thread `QTimer`) releases it after `idle_release_minutes` idle or while a fullscreen app is foreground (`fullscreen.foreground_is_fullscreen`), reloading transparently on next use. `transcriber._add_cuda_dll_dirs()` injects the pip CUDA DLL folders into the DLL search path before importing `faster_whisper` — required or GPU load fails.
5. Post-processing in `_worker` produces the **logical** text, then the **display** text — keep these distinct:
   - `logical = corrections.apply(text)` — deterministic learned fixes (see below).
   - Optional, explicit `chatgpt_enabled` pass through `TextEditor` after corrections, with a 20-second total deadline (including enabled session refresh). Preserve the pre-edit text as optional `original_text` history metadata. Local-LLM/Ollama polish was removed in 1.12.0.
   - The chosen logical text goes to `history.add()` **as-is**. Only the pasted copy runs through `corrections.format_bidi()` (config `bidi_isolate`), which wraps Latin runs in U+2066/U+2069 isolates so English stays LTR inside Hebrew. Never store isolate characters in history or corrections — they would leak into the learning layer.
   - `DestinationGuard` observes foreground changes on the GUI thread; a switch away/back also blocks delivery. Save and notify instead of pasting into a different window. `paste_text()` checks the destination again immediately before native `Ctrl+V`, with optional clipboard restore.

Single-instance guard: a named Windows mutex acquired at the top of `main.py` (before the heavy ML imports); a duplicate launch exits instantly.

Launch detail: `scripts/run_mywishper.vbs` starts the **base** interpreter directly with `__PYVENV_LAUNCHER__` set to the venv python, so the app runs as a *single* process (a venv launcher would spawn a second) while keeping the venv's `sys.prefix`/site-packages (so CUDA + wordfreq still resolve).

## GPU and environment

- GPU inference needs the NVIDIA CUDA runtime DLLs from the pip packages `nvidia-cuda-runtime-cu12`, `nvidia-cublas-cu12`, `nvidia-cudnn-cu12` (installed by `scripts/setup.ps1` only when an NVIDIA card is detected). Without them, `faster-whisper` falls back to (slow) CPU.
- The global hotkey uses native `RegisterHotKey` (no admin needed); `paste.py` injects Ctrl+V via native `keybd_event`. The `keyboard` library is no longer a dependency. If a hotkey combo is already claimed by another app, `RegisterHotKey` fails and the UI/tray surfaces it (pick another combo in Settings).
- Console output can hit Windows `charmap` encoding errors on Hebrew text (see `app_run_log.txt`); this is cosmetic logging, not a transcription failure. `update.ps1` is kept ASCII-only so Windows PowerShell 5.1 parses it regardless of code page.

## Microphone and fullscreen

Selected microphones must never silently fall back when disconnected. Keep the missing selection visible in Settings and show an actionable warning. Numeric capture diagnostics (duration, RMS, peak, VAD duration and decode time) may be logged; never save dictated audio or log its contents. See `docs/unified-history-validation.md` for the 1.13.3 hardware/model measurements and their limits.

Fullscreen pause (`release_on_fullscreen`): always synchronize recording-hotkey pause/resume before idle/loading/model guards. Unregister the recording shortcut during fullscreen and guard queued callbacks before any model load or HUD. Keep the clipboard shortcut/watcher available. On entry finish existing capture as background transcription with destination 0 (save, never paste); defer unload until busy work finishes. On exit re-register the current shortcut without eager model loading and warn once if another app claimed it. Preserve pause when rebinding settings. `fullscreen.py` must use pointer-sized HWND/HMONITOR signatures on Windows x64.
