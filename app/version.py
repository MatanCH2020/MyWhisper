"""Single source of truth for the app version (shown in Settings, compared
against the latest GitHub release by the in-app updater)."""
from functools import lru_cache

__version__ = "1.17.0"


@lru_cache(maxsize=1)
def development_copy():
    """A Windows preview can share the next stable version's number."""
    import subprocess
    import sys
    from pathlib import Path
    if sys.platform != "win32":
        return False
    root = Path(__file__).resolve().parent.parent
    if not (root / ".git").exists():
        return True
    tag = "v" + __version__
    try:
        result = subprocess.run(
            ["git", "describe", "--tags", "--exact-match", "--match", tag, "--dirty"],
            cwd=root, capture_output=True, timeout=2, creationflags=subprocess.CREATE_NO_WINDOW)
        return result.returncode != 0 or result.stdout.strip() != tag.encode()
    except (OSError, subprocess.SubprocessError):
        return True
