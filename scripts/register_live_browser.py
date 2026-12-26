"""Opt-in Windows native messaging registration for an explicitly chosen extension."""
import argparse
import json
from pathlib import Path
import re
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from browser_live import host_directory


def main():
    import winreg
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True, choices=("chrome", "edge"))
    parser.add_argument("--extension")
    parser.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    name = "digital.matan.mywhisper"
    vendor = r"Google\Chrome" if args.browser == "chrome" else r"Microsoft\Edge"
    path = rf"Software\{vendor}\NativeMessagingHosts\{name}"
    root = host_directory()
    manifest = root / (args.browser + ".json")
    if args.remove:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            if winreg.QueryValue(key, "") != str(manifest):
                raise SystemExit("Different provider registered")
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        return
    if not re.fullmatch("[a-p]{32}", args.extension or ""):
        parser.error("Specify the ID of the unpacked MyWhisper extension")
    root.mkdir(parents=True, exist_ok=True)
    channel = root / "channel"
    if not channel.exists():
        channel.write_text("mywhisper-" + secrets.token_hex(24), encoding="ascii")
    launcher = root / "live-host.cmd"
    script = Path(__file__).with_name("live_browser_host.py").resolve()
    launcher.write_text(f'@echo off\n"{sys.executable}" -u "{script}"\n', encoding="mbcs")
    manifest.write_text(json.dumps(dict(name=name, description="MyWhisper Live",
        path=str(launcher), type="stdio",
        allowed_origins=[f"chrome-extension://{args.extension}/"])), encoding="utf-8")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(manifest))


if __name__ == "__main__":
    main()
