---
paths:
  - "app/macos_*.py"
  - "app/mlx_transcriber.py"
  - "app/config.macos.example.json"
  - "app/platform_support.py"
  - "scripts/*macos*"
  - "scripts/fetch_mac_assets.py"
  - "docs/macos-beta.md"
  - "requirements-macos*"
  - "tests/test_macos_*.py"
  - ".github/workflows/macos-beta.yml"
---

# Mac beta boundaries

`app/platform_support.py` owns platform capabilities, writable paths and default overrides. Mac uses `mlx`/Metal with `mlx-community/ivrit-ai-whisper-large-v3-mlx`, recording shortcut `ctrl+alt+space` and clipboard shortcut `ctrl+alt+v`. User data lives in `~/Library/Application Support/MatanDigital/MyWhisper`, logs in `~/Library/Logs/MatanDigital/MyWhisper`; never write into the app bundle. `CLOUD_SUPPORTED` is false on Mac: do not expose ChatGPT setup there.

Keep microphone/accessibility permissions and the verified model download reachable through `macos_setup.py`. Mac beta targets Apple Silicon, macOS 15+ and 16GB+ RAM; use `docs/macos-beta.md`, `tests/test_macos_contracts.py`, `tests/test_macos_native.py` and `scripts/test_macos.py`. Follow the separate prerelease/DMG workflow in `RELEASING.md`; Mac prereleases must not replace Windows latest. CI/build success is not evidence of real microphone, permissions or Metal performance.
