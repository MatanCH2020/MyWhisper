"""Build a self-contained Windows bootstrap from the exact reviewed Git tag."""
import argparse
import base64
import hashlib
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
COMMIT = re.compile(r"[0-9a-f]{40}")


def render(template, tag, commit, install, updater):
    if not TAG.fullmatch(tag) or not COMMIT.fullmatch(commit):
        raise ValueError("Expected a stable tag and full Git commit")
    text = template.decode("ascii")
    fields = {"TAG": tag, "COMMIT": commit}
    for name, data in (("INSTALL", install), ("UPDATER", updater)):
        if not data.strip():
            raise ValueError("Missing installer component")
        fields[name + "_SHA"] = hashlib.sha256(data).hexdigest()
        fields[name + "_DATA"] = base64.b64encode(data).decode("ascii")
    for name, value in fields.items():
        marker = f"@{name}@"
        if text.count(marker) != 1:
            raise ValueError(f"Missing or repeated template marker {marker}")
        text = text.replace(marker, value)
    return ("\r\n".join(text.splitlines()) + "\r\n").encode("ascii")


def package(tag):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT)

    if not TAG.fullmatch(tag):
        raise ValueError("A stable release tag is required")
    commit = git("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}").decode().strip()
    if git("rev-parse", "HEAD").decode().strip() != commit:
        raise ValueError("Build from the reviewed tagged commit")
    version = git("show", f"{commit}:app/version.py").decode()
    if not re.search(rf'^__version__ = "{re.escape(tag[1:])}"$', version, re.M):
        raise ValueError("Version does not match tag")
    return render(git("show", f"{commit}:scripts/MyWhisper-Setup.cmd"), tag, commit,
                  git("show", f"{commit}:scripts/install.ps1"), git("show", f"{commit}:app/updater.py"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    artifact = package(args.tag)
    path = ROOT / "dist/MyWhisper-Setup.cmd"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(artifact)
    print(f"{hashlib.sha256(artifact).hexdigest()}  {path}")
