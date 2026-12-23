"""Exercise the full Git transaction against a disposable local origin only."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import updater


OFFLINE = {"GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}


def git(root, *args):
    return updater.run(root, "git", *args)


@unittest.skipUnless(shutil.which("git"), "Git required")
class OfflineTransactionTest(unittest.TestCase):
    def test_detached_install_and_rollback_from_local_origin(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, OFFLINE):
            origin = Path(folder).resolve() / "repository"
            origin.mkdir()
            git(origin, "init", "-b", "fixture")
            (origin / ".gitignore").write_text(".venv/\n.update-backups/\nhistory.json\nconfig.json\nclips.json\n")
            (origin / "app").mkdir()
            (origin / "scripts").mkdir()
            (origin / "scripts/verify_install.py").write_text("raise AssertionError('do not run')\n")
            commits = []
            for version in ("0.0.1", "0.0.2"):
                (origin / "app/version.py").write_text(f'__version__ = "{version}"\n')
                git(origin, "add", ".")
                git(origin, "-c", "user.name=Offline", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "fixture")
                commits.append(git(origin, "rev-parse", "HEAD"))
            git(origin, "update-ref", "refs/tags/v0.0.2", commits[1])
            for fail in (False, True):
                with self.subTest(failure=fail):
                    self.exercise(origin, *commits, "v0.0.2", fail)

    def exercise(self, origin, old, target, tag, fail):
        """The caller supplies an isolated source and a fresh sibling directory."""
        self.assertEqual(os.environ.get("GIT_ALLOW_PROTOCOL"), "file")
        root = origin.parent / ("rollback" if fail else "success")
        self.assertFalse(root.exists())
        git(origin.parent, "clone", "--no-tags", "--no-checkout", "--no-hardlinks",
            str(origin), str(root))
        self.assertEqual(Path(git(root, "remote", "get-url", "origin")).resolve(), origin)
        git(root, "checkout", "--detach", old)
        self.assertEqual(git(root, "tag", "--list", tag), "")
        marker = root / ".venv" / "marker"
        marker.parent.mkdir()
        marker.write_bytes(b"before")
        data = {"history.json": b'["sample"]', "config.json": b"{}", "clips.json": b"[]"}
        for path, contents in data.items():
            (root / path).write_bytes(contents)
        stages, progress = [], []

        def inert_setup(install_root, callback):
            self.assertEqual(root, install_root)
            self.assertEqual(git(root, "rev-parse", "HEAD"), target)
            marker.write_bytes(b"after")
            callback("verify")
            if fail:
                raise RuntimeError("synthetic verification failure")

        with patch.object(updater.urllib.request, "urlopen", side_effect=AssertionError("network")), \
                patch.object(updater, "launch_window", side_effect=AssertionError("UI")), \
                patch.object(updater, "_install", side_effect=inert_setup) as install:
            resolved, backup_id = updater.prepare_window_update(root, progress.append, tag)
            self.assertEqual(resolved, tag)
            self.assertEqual(git(root, "rev-parse", "HEAD"), old)
            self.assertEqual(progress[0], 0)
            self.assertEqual(progress[-1], 100)
            backup = root / ".update-backups" / backup_id
            state = json.loads((backup / "state.json").read_text())
            self.assertEqual(state, {"branch": "HEAD", "commit": old, "target": target})
            with zipfile.ZipFile(backup / "code.zip") as archive:
                self.assertEqual(archive.read("app/version.py").decode().strip(),
                                 git(root, "show", f"{old}:app/version.py"))
                self.assertFalse(set(data).intersection(archive.namelist()))
            kwargs = dict(backup_id=backup_id, expected_commit=target, progress=stages.append)
            if fail:
                with self.assertRaisesRegex(RuntimeError, "previous version restored.*synthetic verification"):
                    updater.apply_update(root, resolved, **kwargs)
                self.assertEqual((backup / "failed-environment/marker").read_bytes(), b"after")
            else:
                self.assertEqual(updater.apply_update(root, resolved, **kwargs), backup)
            install.assert_called_once()
        self.assertEqual(stages, ["install", "verify"] + (["restore"] if fail else []))
        self.assertEqual(git(root, "rev-parse", "HEAD"), old if fail else target)
        self.assertEqual(git(root, "rev-parse", "--abbrev-ref", "HEAD"), "HEAD")
        self.assertEqual(git(root, "status", "--porcelain"), "")
        self.assertEqual(marker.read_bytes(), b"before" if fail else b"after")
        self.assertEqual((backup / ".venv/marker").read_bytes(), b"before")
        for path, contents in data.items():
            self.assertEqual((root / path).read_bytes(), contents)
