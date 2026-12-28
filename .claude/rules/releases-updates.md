---
paths:
  - "app/version.py"
  - "app/updater.py"
  - "CHANGELOG.md"
  - "RELEASING.md"
  - "docs/index.html"
  - "scripts/sync_release.py"
  - "scripts/update*.ps1"
  - "scripts/install*.ps1"
  - "scripts/MyWhisper-Setup.cmd"
  - "scripts/setup.ps1"
  - "tests/test_updater.py"
  - "tests/test_startup.py"
  - "tests/test_changelog.py"
---

# Releases and updates

`app/version.py` is the version source of truth; `CHANGELOG.md` supplies the in-app What's New content and GitHub release notes. The version, newest changelog section, README, Pages site, git tag and GitHub release must agree.

**Standing instruction from Matan:** publish only when he asks for a release. After each completed user-visible change, update the local app, `CHANGELOG.md` and the installation guide, and commit to a working branch. Do not push to `main`, create a tag or GitHub release, or change the public site or downloads until the user asks. A release request covers that version only; then follow `RELEASING.md` and the steps below. Update the current unreleased section as work accumulates; after a version is published, bump the version for subsequent application changes. Never fabricate past releases or retag an existing release. Documentation-only corrections do not require an app version bump.

Run `scripts/sync_release.py` to regenerate release information in README and docs/index.html, then `--check`; CI rejects stale content or changes to application code under an already tagged version. Run relevant regressions, installation checks and real UI/hardware checks. Inspect staged files for user data. Commit and push the authorized changes, wait for CI on the exact commit, publish a matching tag/release with the installer asset, and verify the public Pages URL and download. Do not claim completion while these are still unverified; report any real blocker.

`main._check_update` polls stable GitHub releases. `app/updater.py` validates the release tag/version, refuses dirty checkouts, backs up code and the environment, installs the exact tag and restores on failure. There is no hard reset. The Windows settings page downloads the tag and backs up the environment with byte progress before shutdown. The hidden host for `scripts/update_window.ps1` displays a native progress window before acknowledging handoff. Its base Python worker verifies the prepared backup and checkout under the update locks; keep console children hidden and release both locks before relaunch. `scripts/update.ps1` remains a legacy command-line entry point. `scripts/install.ps1` installs the latest published stable tag in `%USERPROFILE%\MyWhisper`; `scripts/MyWhisper-Setup.cmd` is the downloadable wrapper. Automatic login startup is opt-in via `scripts/install_autostart.ps1` and forwards `--startup` through the VBS launcher, keeping the main window hidden. Manual launch opens the main window.

Update lifecycle: explicit quit sets `MainWindow._force_close` before quitting Qt; X still hides to tray. The Windows updater relaunches after a successful update or successful rollback unless `restart_after_update` is exactly boolean false or `--no-restart` is given. Preserve the existing Startup shortcut and `StartupApproved` state during updates; never re-enable a deliberately disabled login entry. See `tests/test_updater.py`, `tests/test_startup.py` and `scripts/check_quit_lifecycle.py`.
