# AGENTS.md

Read STATUS.md before resuming. It separates the integration build from the released installer. Use new branches from freshly fetched origin/main, push only the working branch and leave merge, tags, distribution and deployment to the development bot. All publication steps described below are for that release owner.

For 1.17.0 keep hud_theme in both example configurations, DEFAULTS and README. The Windows destination guard compares the active window, GUI thread and focus handle, and listens for accessible context changes. Identity of a chat cannot be guaranteed by Windows events alone. Run native paste acceptance only inside a disposable guest with clipboard, network and device sharing disabled, following scripts/check_dictation_guest.py. Never paste test text on an active user desktop.


This file provides guidance to Codex (Codex.ai/code) when working with code in this repository.

## What this is

MyWhisper (brand: **Matan Digital**) is a local Hebrew dictation tool with a stable Windows distribution and a separate Apple Silicon Mac beta. The user presses a global hotkey, speaks Hebrew, and the speech is transcribed locally (`faster-whisper` on Windows, GPU with CPU fallback) and auto-pasted into the guarded destination. Local dictation is free and works offline after the initial model download. Optional cloud writing sends only the recognized text, requires internet and an eligible ChatGPT account, and uses its plan quota without paid API fallback. The README is in Hebrew and is the primary user-facing doc; `docs/index.html` is the GitHub Pages landing page.

## Commands

All Python runs through the isolated venv (`.venv`, Python 3.12 — the ML stack lacks 3.14 wheels). Run from the project root. Operational scripts live in `scripts/` but are all written to `cd` to the repo root themselves (`$root = Split-Path $PSScriptRoot -Parent`), so they can be invoked from anywhere.

```powershell
# One-time setup: creates .venv (Python 3.12) and installs deps; CUDA libs only
# when an NVIDIA card is detected (requirements-cuda.txt is a ~2GB download)
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1

# Sanity check: records 4s from the mic and transcribes (verifies GPU + Hebrew)
# First run downloads the Whisper model (~1.5-3 GB)
.\.venv\Scripts\python app\check_gpu.py

# Run the app
.\.venv\Scripts\python app\main.py

# Run without a console window (manual launch opens the main window)
wscript scripts\run_mywishper.vbs

# Install/remove Windows autostart (creates MyWhisper.lnk in Startup folder)
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
```

```powershell
# All unit tests (corrections + history + UI layers)
.\.venv\Scripts\python -m unittest discover tests

# One module / one test (tests/ is a namespace package — no __init__.py needed)
.\.venv\Scripts\python -m unittest tests.test_clipui
.\.venv\Scripts\python -m unittest tests.test_clipui.ClipboardWindowTest.test_escape_closes_and_size_survives_reopen
```

Tests are pure `unittest` with no network/GPU dependency. The Qt-touching suites (`test_widgets.py`, `test_clipwatch.py`) set `QT_QPA_PLATFORM=offscreen` at import time and reuse one `QApplication`, so they need no display.

Printing Hebrew from a test or one-off script hits the Windows `charmap` console codec. Prefix with `PYTHONIOENCODING=utf-8` when a script prints Hebrew; `unittest` itself is unaffected.

No linter is configured. `app/check_gpu.py` is the manual smoke test for the transcription pipeline; `app/model_check.py` / `app/gpu_infer_check.py` are similar diagnostics. Runtime logs go to `mywhisper.log` (UTF-8, rotating) via `app/applog.py`.

## Architecture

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

UI is **PySide6 (Qt)** — chosen over Tkinter because Tk 8.6 has no real bidi/RTL support (Hebrew + embedded English rendered scrambled and laggy). Qt runs on the **main thread** (`QApplication.exec()` in `main.py`); the tray and hotkey/transcription run off it and talk back via Qt **signals** (`AppUI.set_overlay_state` / `open_settings` / `request_quit` are thread-safe). The app is globally `RightToLeft`. UI layer files:
- `app/theme.py` — design system: `LIGHT`/`DARK` palettes (token dicts), `build_qss(palette)` (one app-wide stylesheet), `pick_font()`, plus the `FS` type scale and `SP`/`RADIUS` spacing tokens. Active theme persisted in config `theme`. **Prefer a named QSS role over an inline stylesheet**: `build_qss` defines `#hint`, `#fieldlabel`, `#cardtext`, `#statusok`, `#toast`, `#morebtn`, and a widget opts in with `setObjectName(...)`. To swap a role at runtime use `ui._set_role()` — it clears any inline sheet first, because an inline rule outranks the global one and would freeze the widget on its old look.
- `app/icons.py` — color-aware line icons drawn with QPainter (`icon(name, color, size)`); no extra deps.
- `app/widgets.py` — reusable `FramelessWindow` (rounded + drop shadow + native edge-resize via `startSystemResize`/`startSystemMove`), `TitleBar` (branded, draggable, theme toggle + min/close), `NavRail` (side nav, emits `selected`, `set_tooltips()`), `ToggleSwitch`, `Card`. `ToggleSwitch` overrides `hitButton()`: it paints its own 46×26 track and carries no label, and QCheckBox's default hit area is only the indicator — so without the override ~84% of the visible switch silently ignored clicks. Any custom-painted QCheckBox here needs the same treatment.
- `app/ui.py` (shell and dialogs; pages are split into `app/ui_pages/`) — `MainWindow(FramelessWindow)` = title bar + nav rail + `QStackedWidget` of three pages: **תמלולים** (search + per-card copy/delete), **מילון** (learned corrections + the English glossary), **הגדרות** (recording shortcut and microphone first, with optional sections below). `AppUI(QObject)` is the controller — a **pure callback shell**: `main.py` injects every backend function (`english_terms=`, `model_status`, `clear_clips`, …) and each defaults to a no-op lambda, so `ui.py` never imports the transcription stack. History cards are rich-text `QLabel` with `dir="rtl"`; each Hebrew word is an `<a href="idx:tok">` link (`on_word_clicked` → `CorrectionDialog`), unknown words styled red. `Overlay` (`app/overlay.py`, re-exported by `ui.py`) is the frameless recording HUD anchored to the cursor monitor per recording; `ChangelogDialog` shows "what's new"; `Toast` is the non-blocking bottom-of-window message used for undo-after-delete.

  Performance notes for the history page, all learned by measurement — Qt re-lays out the whole scroll area on **every** insert, so cost tracks cards-on-screen, not history size (100 cards ≈ 490 ms per rebuild, 25 ≈ 150 ms):
  - `HISTORY_PAGE` (25) plus a "הצג עוד" footer; `_page_limit` grows a page at a time and resets on a new query.
  - The search box is debounced (200 ms) — bound straight to `textChanged` it rebuilt every card on every keystroke.
  - `card_html` is memoised in `_html_cache`; **any dictionary change must call `_invalidate_cards()`** or corrected words keep rendering red.
  - A finished transcription calls `prepend_transcription()` (insert one card) rather than a full refresh; `AppUI._history_dirty` defers the work when the window is hidden and `_show_window` catches up.

  Theme switching updates the existing native window with palette-bound styles and widget `set_palette()` methods. Keep page, search, drafts and scroll positions; never close/recreate the window for a theme change.

  `QMessageBox.question()`'s standard buttons render as English "Yes"/"No" in this all-Hebrew UI — build destructive confirmations with explicit `addButton()` calls and make Cancel both the default and the escape button.

The tray (`tray.py`) is a native `QSystemTrayIcon`. Sounds (`sounds.py`, generated by `make_sounds.py`) live in `app/assets/`. The main window opens on launch and is forced to the foreground (`SetForegroundWindow`) since a wscript-launched process can't normally grab focus.

Launch detail: `scripts/run_mywishper.vbs` starts the **base** interpreter directly with `__PYVENV_LAUNCHER__` set to the venv python, so the app runs as a *single* process (a venv launcher would spawn a second) while keeping the venv's `sys.prefix`/site-packages (so CUDA + wordfreq still resolve).

## Settings page (1.16.3)

`app/ui_pages/settings_page.py` owns the compact page. Keep the recording shortcut and microphone test visible without scrolling at both 900×680 and the 720×560 minimum. Shortcut capture/presets appear only after “שינוי קיצור”; `HotkeyEdit.accept_combo()` updates the accepted value only after a successful backend rebind. Esc cancels capture without closing the window; a rejected shortcut keeps the previous value.

`SettingsSection` provides full-width, keyboard-operable disclosure headers with an accessible name, open/closed description and visible focus. The four optional sections are “מראה וצלילים”, “תמלולים והעתקות”, “עריכת טקסט עם ChatGPT” (supported platforms only), and “עזרה ועדכונים”. Opening a section changes presentation only, never saved settings or cloud consent. Sound customization, account options and technical details are nested disclosures. Preserve open sections, focus and scroll on theme changes.

The microphone meter and speaking hint appear only during a test. Refresh device choices on entry; retain a disconnected selection and its warning rather than silently selecting another device. Stop testing when leaving settings. Keep the main dictation status concise; model/device details belong under help. Status errors link to technical help on Windows or Mac setup/permissions. Reopening settings from the tray resumes its status polling.

The main-window cloud setup button uses `_open_cloud_setup()` to open the relevant section and focus the next action. Distinguish login, eligibility, model selection and explicit activation; connection alone must leave cloud editing off. Regressions live in `tests/test_ui_pages.py` and `tests/test_cloud_modes.py`; use synthetic callbacks/data for screenshots (`app/make_screens.py`), never personal history or account details.

## Self-improving correction layer (`app/corrections.py`)

The accuracy-learning feature. State lives in three JSON files in the project root: `corrections.json` (`{wrong: right}`), `dictionary.json` (approved Hebrew words) and `english_terms.json` (English/tech glossary, seeded with defaults on first use). Flow:

- **Detect**: `flag_tokens(text)` splits a transcription into tokens; a Hebrew word is flagged "unknown" when it's not approved, not a correction target, and absent from the **wordfreq** Hebrew lexicon (offline) — also trying prefix-stripped forms (ו/ה/ב/כ/ל/מ/ש) to cut false positives. The history UI renders each card as a Qt rich-text `QLabel` (`dir="rtl"`) with each Hebrew word an `<a>` link; unknown words are styled red (gated by config `highlight_unknown`). wordfreq lookups are memoized (`_in_lexicon` lru_cache) and the JSON files are mtime-cached so rendering many cards stays fast.
- **Correct**: clicking a word opens a popup → `add_correction(wrong, right)` (also approves `right`) or `approve_word(word)`. The edited entry is rewritten via `apply_corrections` + `history.update(index, text)`. `suggest_similar()` offers close matches from the Hebrew wordlist.
- **Learn**: `apply(text)` whole-word-replaces known mistakes on every future transcription; `bias_terms()` builds the Whisper `hotwords` string with a deliberate priority order — newest English glossary terms first (highest signal for mixed dictation), then correction targets, then the most recently approved dictionary words filling the remaining slots, bounded at `_MAX_BIAS_TERMS` (100). The transcriber further bounds vocabulary by actual token count. `scripts/check_mixed_dictation.py` checks public/synthetic audio locally without microphone or cloud; see `docs/mixed-dictation-validation.md` for measured results and limitations.

If `wordfreq` is unavailable, detection degrades gracefully (nothing is flagged); the rest still works.

## Optional ChatGPT editing (`chatgpt_auth.py`, `cloud_http.py`, `text_editor.py`)

OFF by default on installation and upgrade. Login does not enable editing. Use the official public-client OAuth/PKCE loopback flow and Responses endpoint, never another app's credentials or a shared API key. Each issued client ID + verified subject has a separate DPAPI-encrypted record under `%LOCALAPPDATA%/MatanDigital/MyWhisper/chatgpt.dpapi`, outside the repository. UI receives callbacks/status only.

Verify ID-token RSA signature/JWKS, issuer/audience/expiry/nonce and granted direct-use scopes. Preserve the host ID and issued registration on logout. Refresh tokens only while enabled, serialized; discard/cancel work on disable or account change. Fetch account model catalogs only on explicit login/switch/refresh. Preserve valid existing selections. For a new selection prefer available `gpt-6.1-terra` with reasoning `low`; otherwise require model selection.

Use the persistent HTTP pool, one text-only Responses request with `store=false`, `stream=true`, no tools/history/retries. Only `response.completed` and completed assistant text qualify for delivery; timeout, partial/late/error results fall back to the corrected local text. Never log dictated text, tokens or hinted authorization URLs. Quota/terminal permission errors stop further edit requests and remain on the local path; never switch to paid API billing.

`tests/test_chatgpt.py` covers these contracts without live accounts. `scripts/benchmark_chatgpt.py` supports named synthetic cases (`--case`, repeatable), model comparisons and `--rounds`. It requires cloud mode already enabled or explicit `--allow-plan-use` authorization and acquires the app's single-instance lock; close the normal app first to avoid concurrent refresh-token rotation. Never run live account benchmarks merely to validate documentation. Real latency/quality cannot be claimed from mocks. `scripts/check_dictation_delivery.py` checks native Windows paste and foreground guarding without personal data; close the normal app first to prevent its watcher recording the test.

## Clipboard history (`clips.py`, `clipwatch.py`, `clipui.py`)

A unified picker: `clips.py` records copied text/images and final logical dictations before paste. `history.py` remains separate for corrections/learning. Pausing clipboard capture affects external copies only; disabling `clipboard_history` prevents new picker capture, dictation additions and legacy import. Import existing transcriptions once with preserved dates and exact-text deduplication; persist `unified_history_imported` only after a successful merge. Deletion from the picker does not delete transcription history. Opened with its own hotkey (`clipboard_hotkey`, default `` ctrl+` ``), which lists every clip with search and a full text/image preview; selecting a row previews it, while the copy button, Enter or double-click puts it back on the clipboard for the user to paste themselves (it does **not** auto-paste — that was the explicit product decision).

- **`clipwatch.ClipboardWatcher`** hooks `QClipboard.dataChanged` on the Qt main thread. Three things it must never record, in order of importance:
  1. **Secrets.** Password managers tag their clipboard writes with formats like `ExcludeClipboardContentFromMonitorProcessing` and `Clipboard Viewer Ignore` precisely so history tools skip them. Parse `CanIncludeInClipboardHistory` as a DWORD: exactly 1 allows local capture, 0 or malformed data blocks it. Explicit exclusion markers always win; `CanUploadToCloudClipboard` does not control local history. Honouring `_SECRET_FORMATS` is what separates this from a password logger — `tests/test_clipwatch.py` covers all five markers, and that coverage should not be weakened.
  2. **Our own writes.** Windows ignores our exact clipboard sequence numbers under the clipboard lock, including restoration. Qt picker writes also check ownership. Mac uses bounded suppression. Never read clipboard content at startup. The storage layer screens new text for common credential shapes before persistence.
  3. **Anything while paused** — `set_paused()` is user-facing (Settings) and persists via `clipboard_paused`.
- **`clips.py`** is the store (`clips.json` + `clip_images/`). Text has a high safety limit of 50,000 entries with pinned items protected — a long searchable history is the point — but a single entry over `MAX_TEXT_CHARS` (100k) is skipped so one copied log file can't bloat every load, and re-copying an existing string moves it to the top instead of duplicating. Images *are* capped (`MAX_IMAGES`, excluding pinned favourites; identical PNGs are deduplicated by SHA-256), and eviction deletes the PNG. `delete()` returns `(entry, index)` for undo, mirroring `history.py`.
- **`clipui.ClipPicker`** is a draggable/resizable `FramelessWindow` with native window controls and `QSizeGrip`. A `QSplitter` separates content-only rows (three text lines or larger aspect-preserving image previews, with different row heights) from full text/image previews. Fit, zoom, 100% and expanded preview are available; Esc first leaves expanded preview, then closes the picker. Bulk deletion requires explicit Hebrew confirmation. The shortcut hides the picker only when `is_foreground()` is true; the hotkey reopens on the newest items with a cleared query. Explicit menu opening may retain the active search. `platform_support.py` owns pointer-sized Windows activation calls; verify foreground ownership and use bounded retry/taskbar notification on denial, never force always-on-top. Keep geometry within the cursor monitor's available area and secondary actions compact on short windows. Regressions: `test_clipui`, `test_clip_foreground`.

## Config (`config.json`, defaults in `config.py`)

Runtime source of truth is `config.json` (gitignored, per-user; created from the tracked `app/config.example.json` by `setup.ps1` on Windows); `config.py` merges it over platform-adjusted `DEFAULTS` (so missing keys are fine). **Add a new key in all three places**: `DEFAULTS`, `config.example.json`, and the README key table; also update `app/config.macos.example.json` when applicable. The Windows default recording hotkey is `ctrl+space`; Mac overrides are described below.

Keys by group:
- *Transcription*: `backend` (`faster-whisper` on Windows, `mlx` on Mac), `model` (Windows default `ivrit-ai/whisper-large-v3-ct2`; `ivrit-ai/whisper-large-v3-turbo-ct2` is the faster alternative; preserve explicit existing selections), `language`=`he`, `device`, `compute_type`, `beam_size`, `beam_size_cpu`, `cpu_threads`, `vad_filter`, `initial_prompt`, `glossary_prompt`.
- *Capture / paste*: `hotkey`, `input_device`, `max_record_seconds` (Esc cancels a recording; the cap auto-stops a forgotten one), `restore_clipboard`, `clipboard_restore_delay`.
- *Resources*: `idle_release_minutes`, `release_on_fullscreen` (both drive `_resource_poll`'s model unload).
- *Clipboard history*: `clipboard_history` (master switch — when off, no watcher and no second hotkey are created at all), `clipboard_hotkey`, `clipboard_paused` (external copies only), `unified_history_imported` (one-time legacy import marker).
- *UI*: `theme`, `sounds`, `sound_volume`, `highlight_unknown`, `bidi_isolate`.
- *Updates*: `restart_after_update` (default true; separate from Windows login startup).
- *ChatGPT*: `chatgpt_enabled` (strict boolean, default false), `chatgpt_model` (account-catalog slug, default empty), `chatgpt_browser` (system or an explicitly selected installed external browser, e.g. chrome). Never store credentials in config.

## Explicit support reports and download metrics

`app/support.py` builds allowlisted diagnostics and sends a single explicit support POST;
`app/support_ui.py` previews that exact technical snapshot and keeps the draft/request ID
after an uncertain failure. Never read raw logs, history, clips, dictionaries, credentials
or microphone names for a support report. No submission on startup, opening the dialog,
model errors or transcription completion. Only a committed server receipt is success.
The UI receives `support_diagnostics` and `submit_support_report` callbacks from main.

The isolated Sticklight Studio project is `38a07dac-009f-492c-94f3-6d45f52678e9`.
All report/snapshot reads require owner admin in server auth AND database RLS. Google
sign-in alone is not admin. Public submission is write-only, rate/size limited and
idempotent by UUID; unknown diagnostic keys must be rejected, never persisted.
Only public endpoint information belongs in the desktop. No service-role/admin/sync key.

`.github/workflows/download-metrics.yml` triggers an hourly snapshot using GitHub OIDC,
not a shared secret. The Edge Function verifies the exact repo/ref/workflow/event before
collecting all GitHub release pages and committing a complete sample. The repository
variable `MYWHISPER_METRICS_URL` is a public URL, not a credential. Keep previous good
samples on failure; never fabricate pre-baseline daily history or infer users/installations
from downloads. `docs/download-counts.js` uses the same installer-only filter on the public
site. See `docs/monitoring.md`; regressions are in `test_support` and `test_download_metrics`.

## Distribution & updates

`app/version.py` is the version source of truth; `CHANGELOG.md` supplies the in-app What's New content and GitHub release notes. The version, newest changelog section, README, Pages site, git tag and GitHub release must agree.

**Standing user instruction:** After each completed user-visible change, keep the local app, changelog, GitHub repository, release/install downloads and installation guide synchronized. Follow `RELEASING.md`. Update the current unreleased section as work accumulates; after a version is published, bump the version for subsequent application changes. Never fabricate past releases or retag an existing release. Documentation-only corrections do not require an app version bump. Explicit local-only/review-only requests override publication.

Run `scripts/sync_release.py` to regenerate release information in README and docs/index.html, then `--check`; CI rejects stale content or changes to application code under an already tagged version. Run relevant regressions, installation checks and real UI/hardware checks. Inspect staged files for user data. Commit and push the authorized changes, wait for CI on the exact commit, publish a matching tag/release with the installer asset, and verify the public Pages URL and download. Do not claim completion while these are still unverified; report any real blocker.

`main._check_update` polls stable GitHub releases. `app/updater.py` validates the release tag/version, refuses dirty checkouts, backs up code and the environment, installs the exact tag and restores on failure. There is no hard reset. The Windows settings page downloads the tag and backs up the environment with byte progress before shutdown. The hidden host for `scripts/update_window.ps1` displays a native progress window before acknowledging handoff. Its base Python worker verifies the prepared backup and checkout under the update locks; keep console children hidden and release both locks before relaunch. `scripts/update.ps1` remains a legacy command-line entry point. `scripts/install.ps1` installs the latest published stable tag in `%USERPROFILE%\MyWhisper`; `scripts/MyWhisper-Setup.cmd` is only a template. Package the tagged release with scripts/build_windows_installer.py as described in RELEASING.md and attach only dist/MyWhisper-Setup.cmd. Automatic login startup is opt-in via `scripts/install_autostart.ps1` and forwards `--startup` through the VBS launcher, keeping the main window hidden. Manual launch opens the main window.

Update lifecycle: explicit quit sets `MainWindow._force_close` before quitting Qt; X still hides to tray. The Windows updater relaunches after a successful update or successful rollback unless `restart_after_update` is exactly boolean false or `--no-restart` is given. Preserve the existing Startup shortcut and `StartupApproved` state during updates; never re-enable a deliberately disabled login entry. See `tests/test_updater.py`, `tests/test_startup.py` and `scripts/check_quit_lifecycle.py`.

## GPU / environment notes

- GPU inference needs the NVIDIA CUDA runtime DLLs from the pip packages `nvidia-cuda-runtime-cu12`, `nvidia-cublas-cu12`, `nvidia-cudnn-cu12` (installed by `scripts/setup.ps1` only when an NVIDIA card is detected). Without them, `faster-whisper` falls back to (slow) CPU.
- The global hotkey uses native `RegisterHotKey` (no admin needed); `paste.py` injects Ctrl+V via native `keybd_event`. The `keyboard` library is no longer a dependency. If a hotkey combo is already claimed by another app, `RegisterHotKey` fails and the UI/tray surfaces it (pick another combo in Settings).
- Console output can hit Windows `charmap` encoding errors on Hebrew text (see `app_run_log.txt`); this is cosmetic logging, not a transcription failure. `update.ps1` is kept ASCII-only so Windows PowerShell 5.1 parses it regardless of code page.

Selected microphones must never silently fall back when disconnected. Keep the missing selection visible in Settings and show an actionable warning. Numeric capture diagnostics (duration, RMS, peak, VAD duration and decode time) may be logged; never save dictated audio or log its contents. See `docs/unified-history-validation.md` for the 1.13.3 hardware/model measurements and their limits.

Fullscreen pause (`release_on_fullscreen`): always synchronize recording-hotkey pause/resume before idle/loading/model guards. Unregister the recording shortcut during fullscreen and guard queued callbacks before any model load or HUD. Keep the clipboard shortcut/watcher available. On entry finish existing capture as background transcription with destination 0 (save, never paste); defer unload until busy work finishes. On exit re-register the current shortcut without eager model loading and warn once if another app claimed it. Preserve pause when rebinding settings. `fullscreen.py` must use pointer-sized HWND/HMONITOR signatures on Windows x64.

## Clipboard UI updates (1.14.0)

Type filters, image gallery, paging (100 items), local favourites (`pinned`), delete/undo and capture status live in `clipui.py`. Image metadata may include `name` and `sha256`; old entries remain valid. Pinning never removes user files. File-image decoding runs in the clipboard worker, only for local supported image files up to 40MP; never fetch remote URLs. Picker selection callbacks return False on failure so the window stays open. `AppUI.open_clips` and `copy_to_clipboard` are injected; internal history copies use the suppressed copy path. Navigation indices 0/1/2 remain unchanged; index 3 opens the picker. Native screenshot/privacy verification: close MyWhisper, then run `scripts/check_clipboard_capture.py` (temporary data only). Broader audit evidence is in `docs/system-review-1.14.0.md`.

## Local/cloud modes (1.16.0)

`chatgpt_enabled` is the persisted two-mode choice; do not introduce a second competing mode key.
`ModeSelector` is shared by the main window and recording HUD. Explicit clicks opt in without
another confirmation; login alone remains local. During recording, the last choice applies to
the whole recording. Snapshot mode/model/auth generation at stop, and reject stale generations
before sending. Never use current settings to opt an already captured local recording into cloud.
`Overlay` accepts mouse input but must not activate (WM_MOUSEACTIVATE -> MA_NOACTIVATE).
Destination guarding begins at recording start, including switch-away/back. Native synthetic
validation: `scripts/check_cloud_mode_ui.py` and `scripts/check_dictation_delivery.py --auto`.
Cloud writing follows spoken writing instructions, excludes those instructions from the result,
and gently cleans speech with no explicit instructions. It has no tools or external actions.
The manual history scanner retains its separate data-only prompt and 45-second deadline.
The benchmark requires the app closed so only one process rotates refresh tokens. Its explicit
`--allow-plan-use` flag opts in to synthetic evaluation only and never changes the saved mode.

## Spoken writing instructions (1.16.4–1.16.5)

`text_editor.INSTRUCTION` combines all explicit writing requirements in the current recording, including instructions at the end. Self-correction replaces only the conflicting requirement; quoted instructions remain content. Requests do not carry over to later recordings. Add actual emoji only when requested, sparingly where meaningful; “throughout the text” does not mean every line unless explicitly requested. Preserve words, facts and negation alongside emoji.

An explicit WhatsApp drafting request returns only the ready-to-paste message, with short paragraphs and blank lines. Use WhatsApp syntax as needed: `*bold*`, `_italic_`, `~strikethrough~`, `> ` quotes, `- ` bullets or numbered lists. Avoid doubled Markdown delimiters, headings, HTML, Markdown links and code fences; preserve literal URLs. Do not invent quotes or cancelled facts. Explicit plain-text requests override formatting; merely mentioning WhatsApp is not a formatting request. These are model instructions, not a deterministic Markdown converter. Preserve completed response text through delivery rather than adding a regex rewrite layer.

Use `tests/test_chatgpt.py` for transport/prompt regressions and `docs/writing-instructions-validation.md` for synthetic model cases and measured limitations. Mock tests do not establish model compliance, actual WhatsApp rendering, microphone recognition or native paste success.

## Mac beta boundaries

`app/platform_support.py` owns platform capabilities, writable paths and default overrides. Mac uses `mlx`/Metal with `mlx-community/ivrit-ai-whisper-large-v3-mlx`, recording shortcut `ctrl+alt+space` and clipboard shortcut `ctrl+alt+v`. User data lives in `~/Library/Application Support/MatanDigital/MyWhisper`, logs in `~/Library/Logs/MatanDigital/MyWhisper`; never write into the app bundle. `CLOUD_SUPPORTED` is false on Mac: do not expose ChatGPT setup there.

Keep microphone/accessibility permissions and the verified model download reachable through `macos_setup.py`. Mac beta targets Apple Silicon, macOS 15+ and 16GB+ RAM; use `docs/macos-beta.md`, `tests/test_macos_contracts.py`, `tests/test_macos_native.py` and `scripts/test_macos.py`. Follow the separate prerelease/DMG workflow in `RELEASING.md`; Mac prereleases must not replace Windows latest. CI/build success is not evidence of real microphone, permissions or Metal performance.
