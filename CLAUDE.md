# MyWhisper

Local Hebrew dictation (brand: Matan Digital): a stable Windows app and a separate Apple Silicon Mac beta. Python 3.12, PySide6, `faster-whisper` on Windows and MLX on Mac.
A global hotkey records speech, transcribes it locally and pastes the text into the window where the recording started. Optional cloud editing sends only the recognized text and is off by default.
Answer Matan in Hebrew. Code, identifiers and commit messages stay in English. `README.md` is the Hebrew user guide.

## Publishing

- Publish only when Matan asks for a release, and only that version. Until he asks: no push to `main`, no tag, no GitHub release and no change to the public site or downloads.
- GitHub Pages rebuilds the public site from `/docs` on every push to `main`, so a merge to `main` also needs his request.
- After each user-visible change update the local app, the current section of `CHANGELOG.md` and the installation guide, and commit to a working branch.
- `RELEASING.md` is the release procedure. Never invent a past release or move an existing tag.

## Commands

Run from the repository root on Windows, always with the project environment.

- Setup, once: `powershell -ExecutionPolicy Bypass -File scripts\setup.ps1`
- All tests: `.\.venv\Scripts\python -m unittest discover tests`
- One module: `.\.venv\Scripts\python -m unittest tests.test_clipui`
- One test: `.\.venv\Scripts\python -m unittest tests.test_clipui.ClipboardWindowTest.test_escape_closes_and_size_survives_reopen`
- Run the app: `.\.venv\Scripts\python app\main.py`
- Microphone, GPU and model check (records 4 seconds, downloads the model on first run): `.\.venv\Scripts\python app\check_gpu.py`
- Release texts in sync: `.\.venv\Scripts\python scripts\sync_release.py --check`

No linter is configured. The tests need no network, GPU or display. Set `PYTHONIOENCODING=utf-8` for a script that prints Hebrew. Close MyWhisper before running the native check scripts, because they take its single-instance lock or its clipboard.

## Where things are

- `app/main.py` wires everything and runs the state machine: idle, recording, transcribing.
- Qt runs on the main thread. Hotkey and worker threads reach the UI only through signals.
- `app/ui.py` is a pure callback shell. `main.py` injects every backend function, so the UI never imports the transcription code.
- Detailed rules for each area load from `.claude/rules/` when you open its files: dictation, UI, corrections, clipboard, cloud writing, configuration, support and metrics, updates and releases, and the Mac beta.

## Rules that hold everywhere

- Never log, save or send dictated text, audio, clipboard content, tokens or microphone names. Support reports hold allow-listed technical data and go out only on an explicit click.
- Keep the logical text and the display text apart. Bidi isolate characters belong only in the pasted copy, never in history or corrections.
- If the active window changed since the recording started, save and notify. Never paste into a different window.
- Never capture clipboard entries that password managers mark as secret, and don't weaken the tests that cover this.
- Cloud editing needs an explicit choice, and signing in alone doesn't turn it on. On any failure keep the local text. Never fall back to paid API billing.
- A new configuration key goes in `DEFAULTS` (`app/config.py`), `app/config.example.json` and the README table, and in `app/config.macos.example.json` when it applies.
- User files such as `config.json`, `history.json`, `corrections.json`, `dictionary.json`, `clips.json` and logs never enter Git.
- Use synthetic data in tests and screenshots. Never run live account benchmarks without Matan's request.
- Passing tests don't prove microphone, GPU, native paste or real model behavior. Report what you actually checked.
