"""Offline Windows packaging tests. Never invoke setup, uninstall or a live updater."""
import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import build_windows_installer as builder

TEMPLATE = (SCRIPTS / "MyWhisper-Setup.cmd").read_bytes()
TAG = "v2.3.4"
COMMIT = "4" * 40
INSTALL = b"param($Commit,$Tag,[byte[]]$Updater)\nWrite-Output ('fixture ' + $Tag + ' ' + $Commit + ' ' + $Updater.Length)"
UPDATER = b"fixture only\n" * 1500


class PackageTest(unittest.TestCase):
    def test_release_sources_are_read_from_the_tagged_commit(self):
        sources = {"scripts/MyWhisper-Setup.cmd": TEMPLATE, "scripts/install.ps1": INSTALL,
                   "app/updater.py": UPDATER, "app/version.py": b'__version__ = "2.3.4"\n'}

        def read(args, cwd):
            self.assertEqual(cwd, builder.ROOT)
            if args[1] == "rev-parse":
                self.assertIn(args[-1], ("HEAD", "refs/tags/v2.3.4^{commit}"))
                return (COMMIT + "\n").encode()
            self.assertEqual(args[:2], ["git", "show"])
            ref, path = args[2].split(":")
            self.assertEqual(ref, COMMIT)
            return sources[path]

        with patch.object(builder.subprocess, "check_output", side_effect=read):
            data = builder.package(TAG)
            for component in INSTALL, UPDATER:
                self.assertIn(hashlib.sha256(component).hexdigest().encode(), data)
                self.assertIn(base64.b64encode(component), data)
            sources["app/version.py"] = b'__version__ = "2.3.5"\n'
            with self.assertRaises(ValueError):
                builder.package(TAG)

    def test_no_unverified_remote_script_execution(self):
        for name in ("MyWhisper-Setup.cmd", "install.ps1", "update.ps1", "uninstall.ps1"):
            source = (SCRIPTS / name).read_text(encoding="utf-8").lower()
            self.assertNotIn("raw.githubusercontent.com", source)
            self.assertNotIn("invoke-expression", source)
            self.assertNotIn("| iex", source)
        installer = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("--expected-commit $Commit", installer)
        self.assertLess(installer.index("$target -cne $Commit"), installer.index("checkout --detach $Commit"))
        self.assertLess(installer.index("checkout --detach $Commit"), installer.index("setup.ps1"))

    def test_bad_release_parameters_and_empty_components_are_refused(self):
        for args in (("main", COMMIT, INSTALL, UPDATER), (TAG, "HEAD", INSTALL, UPDATER),
                     (TAG, COMMIT, b"", UPDATER), (TAG, COMMIT, INSTALL, b"")):
            with self.assertRaises(ValueError):
                builder.render(TEMPLATE, *args)


@unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell required")
class WindowsBootstrapTest(unittest.TestCase):
    def run_ps(self, command, **extra):
        return subprocess.run(["powershell", "-NonInteractive", "-NoProfile", "-Command", command],
                              env={**os.environ, **extra}, capture_output=True, timeout=20)

    def test_valid_missing_and_changed_payloads(self):
        asset = builder.render(TEMPLATE, TAG, COMMIT, INSTALL, UPDATER)
        command = re.search(rb'-Command "([^"]+)"', asset).group(1).decode("ascii")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "offline test.cmd"
            path.write_bytes(asset)
            result = self.run_ps(command, MW_FILE=str(path))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"fixture {TAG} {COMMIT} {len(UPDATER)}".encode(), result.stdout)
            for prefix, data in ((b"::PS ", INSTALL), (b"::PY ", UPDATER)):
                original = prefix + base64.b64encode(data)
                for bad in (b"", prefix + base64.b64encode(data + b" ")):
                    with self.subTest(prefix=prefix, missing=not bad):
                        path.write_bytes(asset.replace(original, bad))
                        result = self.run_ps(command, MW_FILE=str(path))
                        self.assertNotEqual(result.returncode, 0)
                        self.assertNotIn(b"fixture ", result.stdout)

    def test_double_click_wrapper_with_inert_components(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "MyWhisper-Setup.cmd"
            path.write_bytes(builder.render(TEMPLATE, TAG, COMMIT, INSTALL, UPDATER))
            result = subprocess.run(["cmd.exe", "/d", "/c", path.name], cwd=folder,
                                    capture_output=True, input=b"\r\n", timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"fixture {TAG} {COMMIT} {len(UPDATER)}".encode(), result.stdout)

    def test_uninstall_identity_checks_with_fake_shortcuts(self):
        # Extract only the predicates. No top-level uninstaller operation is executed.
        result = self.run_ps(r"""
$ErrorActionPreference = 'Stop'
$source = [IO.File]::ReadAllText($env:CHECK_SCRIPT)
. ([scriptblock]::Create($source.Substring(0, $source.IndexOf('if (-not $PSScriptRoot)'))))
$root = 'C:\fixture\MyWhisper'
$link = [pscustomobject]@{TargetPath=(Join-Path $env:WINDIR 'System32\wscript.exe')
    WorkingDirectory=$root; Arguments='"C:\fixture\MyWhisper\scripts\run_mywishper.vbs"'}
if (-not (Test-MyWhisperShortcut $link $root $false)) {throw 'desktop'}
if (Test-MyWhisperShortcut $link $root $true) {throw 'startup arguments'}
$link.Arguments += ' --startup'
if (-not (Test-MyWhisperShortcut $link $root $true)) {throw 'startup'}
$link.TargetPath='C:\fixture\other.exe'
if (Test-MyWhisperShortcut $link $root $true) {throw 'target'}
$link.TargetPath=Join-Path $env:WINDIR 'System32\wscript.exe'
$link.WorkingDirectory='C:\fixture\other'
if (Test-MyWhisperShortcut $link $root $true) {throw 'directory'}
$refused=$false
try {Assert-MyWhisperInstallation 'C:\fixture\other' 'C:\fixture\other\scripts'}
catch {$refused=$true}
if (-not $refused) {throw 'ownership'}
""", CHECK_SCRIPT=str(SCRIPTS / "uninstall.ps1"))
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
