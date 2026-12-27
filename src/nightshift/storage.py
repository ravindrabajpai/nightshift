"""Automatic disk hygiene and retention controls for .runs/ workspaces."""

import json
import os
import shutil
import subprocess
from pathlib import Path

from . import process
from .git_ops import RUNS

DEFAULT_MAX_RUNS_GB = 20.0
DEFAULT_KEEP_RUNS = 5
DEFAULT_MIN_FREE_GB = 10.0


def dir_bytes(path):
    """Return total bytes used under path without following symlinks."""
    if not path.exists():
        return 0
    if path.is_symlink() or path.is_file():
        try:
            return path.lstat().st_size
        except OSError:
            return 0
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
        for name in dirs:
            full = os.path.join(root, name)
            if os.path.islink(full):
                try:
                    total += os.lstat(full).st_size
                except OSError:
                    pass
    return total


def remove_tree(path):
    """Best-effort removal of a disposable directory tree."""
    if path.exists() or path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)


def clean_build_artifacts(repo):
    """Remove untracked and gitignored build caches (target/, node_modules/, etc.) from a clean clone."""
    if not (repo / ".git").exists():
        return False
    subprocess.run(
        ["git", "-C", str(repo), "clean", "-fdx", "-q"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return True


def _run_status(folder):
    meta = folder / "batch.json"
    if not meta.is_file():
        return "legacy"
    try:
        return json.loads(meta.read_text()).get("status", "unknown")
    except (OSError, ValueError):
        return "unknown"


def _is_locked(folder):
    return process.held(folder / "lock")


def clean(
    runs_dir=RUNS,
    *,
    max_gb=DEFAULT_MAX_RUNS_GB,
    keep=DEFAULT_KEEP_RUNS,
    include_stopped=False,
    include_legacy=False,
    dry_run=False,
):
    """Reclaim disk space in .runs/ by removing QA copies, build caches, and old finished runs."""
    runs_dir = Path(runs_dir)
    if not runs_dir.is_dir():
        return {
            "runs_dir": str(runs_dir),
            "dry_run": dry_run,
            "before_gb": 0.0,
            "after_gb": 0.0,
            "freed_gb": 0.0,
            "removed_qa_copies": [],
            "cleaned_repos": [],
            "pruned_runs": [],
            "kept_runs": 0,
        }

    before = dir_bytes(runs_dir)
    removed_qa = []
    cleaned_repos = []
    pruned_runs = []

    folders = sorted(
        (p for p in runs_dir.iterdir() if p.is_dir()),
        key=lambda p: p.stat().st_mtime,
    )

    # Phase 1: remove leftover disposable QA clones and clean build caches in finished runs.
    for folder in folders:
        if _is_locked(folder):
            continue
        status = _run_status(folder)
        if status == "running":
            continue
        for qa_copy in sorted(folder.glob("*-copy")):
            if qa_copy.is_dir():
                removed_qa.append(f"{folder.name}/{qa_copy.name}")
                if not dry_run:
                    remove_tree(qa_copy)
        if status == "finished" and (folder / "repo" / ".git").exists():
            cleaned_repos.append(folder.name)
            if not dry_run:
                clean_build_artifacts(folder / "repo")

    # Phase 2: prune oldest eligible runs if total size exceeds max_gb (keeping newest `keep` runs).
    max_bytes = int(max_gb * (1024 ** 3))
    current_bytes = before if dry_run else dir_bytes(runs_dir)
    eligible_statuses = {"finished"}
    if include_stopped:
        eligible_statuses.add("stopped")
    if include_legacy:
        eligible_statuses.add("legacy")

    protected = {p.name for p in folders[-keep:]} if keep > 0 else set()
    for folder in folders:
        if current_bytes <= max_bytes:
            break
        if folder.name in protected or _is_locked(folder):
            continue
        if _run_status(folder) not in eligible_statuses:
            continue
        size = dir_bytes(folder)
        pruned_runs.append({"run": folder.name, "gb": round(size / (1024 ** 3), 3)})
        current_bytes = max(0, current_bytes - size)
        if not dry_run:
            remove_tree(folder)

    after = current_bytes if dry_run else dir_bytes(runs_dir)
    gb = 1024 ** 3
    return {
        "runs_dir": str(runs_dir),
        "dry_run": dry_run,
        "before_gb": round(before / gb, 3),
        "after_gb": round(after / gb, 3),
        "freed_gb": round(max(0, before - after) / gb, 3),
        "removed_qa_copies": removed_qa,
        "cleaned_repos": cleaned_repos,
        "pruned_runs": pruned_runs,
        "kept_runs": len(folders) - len(pruned_runs),
    }


def enforce_budget(
    runs_dir=RUNS,
    *,
    max_gb=DEFAULT_MAX_RUNS_GB,
    keep=DEFAULT_KEEP_RUNS,
    min_free_gb=DEFAULT_MIN_FREE_GB,
):
    """Auto-prune old finished runs before starting a new run, and verify minimum free disk space."""
    runs_dir = Path(runs_dir)
    runs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    report = clean(runs_dir, max_gb=max_gb, keep=keep, dry_run=False)
    free_gb = shutil.disk_usage(runs_dir).free / (1024 ** 3)
    if free_gb < min_free_gb:
        raise RuntimeError(
            f"Low disk space ({free_gb:.1f} GB free, need at least {min_free_gb:.1f} GB). "
            f"Run './nightshift clean --include-stopped --include-legacy' to free space."
        )
    return report
