---
paths:
  - "app/config.py"
  - "app/config*.json"
  - "README.md"
---

# Configuration keys

Runtime source of truth is `config.json` (gitignored, per-user; created from the tracked `app/config.example.json` by `setup.ps1` on Windows); `config.py` merges it over platform-adjusted `DEFAULTS` (so missing keys are fine). **Add a new key in all three places**: `DEFAULTS`, `config.example.json`, and the README key table; also update `app/config.macos.example.json` when applicable. The Windows default recording hotkey is `ctrl+space`; Mac overrides are described below.

Keys by group:
- *Transcription*: `backend` (`faster-whisper` on Windows, `mlx` on Mac), `model` (Windows default `ivrit-ai/whisper-large-v3-ct2`; `ivrit-ai/whisper-large-v3-turbo-ct2` is the faster alternative; preserve explicit existing selections), `language`=`he`, `device`, `compute_type`, `beam_size`, `beam_size_cpu`, `cpu_threads`, `vad_filter`, `initial_prompt`, `glossary_prompt`.
- *Capture / paste*: `hotkey`, `input_device`, `max_record_seconds` (Esc cancels a recording; the cap auto-stops a forgotten one), `restore_clipboard`, `clipboard_restore_delay`.
- *Resources*: `idle_release_minutes`, `release_on_fullscreen` (both drive `_resource_poll`'s model unload).
- *Clipboard history*: `clipboard_history` (master switch — when off, no watcher and no second hotkey are created at all), `clipboard_hotkey`, `clipboard_paused` (external copies only), `unified_history_imported` (one-time legacy import marker).
- *UI*: `theme`, `sounds`, `sound_volume`, `highlight_unknown`, `bidi_isolate`.
- *Updates*: `restart_after_update` (default true; separate from Windows login startup).
- *ChatGPT*: `chatgpt_enabled` (strict boolean, default false), `chatgpt_model` (account-catalog slug, default empty), `chatgpt_browser` (system or an explicitly selected installed external browser, e.g. chrome). Never store credentials in config.
