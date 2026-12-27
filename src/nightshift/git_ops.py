"""Git and atomic file primitives for private run workspaces."""

import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / ".runs"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).rstrip("\n")


def write(path, text):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def private_head(folder):
    """Read the run branch ref directly from the private bare origin."""
    return git(folder, "--git-dir", str(folder / "local.git"), "rev-parse", f"refs/heads/{folder.name}")


def verify_workspace(folder):
    """Ensure the private clone is still on its run branch and points only to its local mirror."""
    repo = folder / "repo"
    origin = str(folder / "local.git")
    if (
        git(repo, "branch", "--show-current") != folder.name
        or (folder / "local.git").is_symlink()
        or git(repo, "remote", "get-url", "--all", "origin") != origin
        or git(repo, "remote", "get-url", "--push", "--all", "origin") != origin
    ):
        raise ValueError("Private branch or origin changed")
