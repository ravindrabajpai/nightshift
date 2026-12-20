import argparse
import json
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

from . import build, operations, quotas
from .projects import ROOT, inspect, paths, search
from .runner import RUNS, execute, load, new_run
from .workers import ask


def report(state):
    result = {k: state[k] for k in ("id", "status", "attempts")}
    if state["patch"]:
        result["patch"] = str(RUNS / state["id"] / state["patch"])
    print(json.dumps(result, indent=2))
    return int(state["status"] == "exhausted")


def run():
    parser = argparse.ArgumentParser(description="Local AI coding")
    sub = parser.add_subparsers(dest="action", required=True)
    lookup = sub.add_parser("search", help="Find local evidence in committed source")
    lookup.add_argument("term")
    lookup.add_argument("--repo", type=Path, default=Path.cwd())
    operations.register(sub)
    usage = sub.add_parser(
        "quotas", help="Check CLI subscription headroom without model turns"
    )
    usage.add_argument("--settings", type=Path, default=ROOT / "settings.toml")
    for action in (
        "inspect",
        "ask",
        "run",
        "resume",
        "status",
        "build",
        "pause",
        "watch",
        "diff",
    ):
        p = sub.add_parser(action)
        if action in ("resume", "status", "pause", "watch", "diff"):
            p.add_argument("id")
            if action == "resume":
                p.add_argument("--retry-blocked", metavar="TASK")
                p.add_argument("--repair-patch", metavar="SHA256")
                p.add_argument(
                    "--reuse-patch",
                    metavar="SHA256",
                    help="Check and review the retained patch again",
                )
            continue
        p.add_argument("--repo", type=Path, default=Path.cwd())
        if action != "ask":
            p.add_argument("--profile", choices=["generic", "verse"])
        if action == "inspect":
            continue
        p.add_argument("prompt", nargs="?")
        p.add_argument("--prompt-file", type=Path)
        p.add_argument(
            "--file",
            action="append",
            default=[],
            help="Tracked path relative to repository root",
        )
        p.add_argument("--settings", type=Path, default=ROOT / "settings.toml")
        p.add_argument("--worker", choices=["direct", "hermes", "command"])
        p.add_argument("--model")
        p.add_argument("--endpoint")
        p.add_argument("--search", help="Include bounded read-only evidence from HEAD")
        if action == "build":
            p.add_argument(
                "--hybrid",
                action="store_true",
                help="Allow frontier CLIs to receive step context and diffs",
            )
            p.add_argument("--queue", type=Path)
            p.add_argument("--seconds", type=int, default=3600)
            p.add_argument(
                "--mirror", type=Path, help="Dedicated local bare Git repository"
            )
            p.add_argument(
                "--trusted-checks",
                action="store_true",
                help="Run checks outside the built-in macOS sandbox",
            )
        if action in ("run", "build"):
            p.add_argument(
                "--check",
                help="One trusted command, split into arguments without a shell",
            )
    a = parser.parse_args()
    if a.action == "quotas":
        policy = tomllib.loads(a.settings.read_text())["hybrid"]
        print(json.dumps(quotas.report(policy), indent=2))
        return 0
    if a.action == "server":
        return operations.server(a)
    if a.action in ("status", "resume", "pause", "watch", "diff"):
        state = load(a.id)
        if state.get("kind") == "build":
            if a.action == "diff":
                return subprocess.call(
                    [
                        "git",
                        "-C",
                        str(RUNS / a.id / "repo"),
                        "diff",
                        "--no-ext-diff",
                        state["base"],
                        state["head"],
                    ]
                )
            if a.action == "pause":
                (RUNS / a.id / "pause").touch()
                print("Pause requested at next checkpoint")
                return 0
            if a.action == "watch":
                return operations.watch(a.id)
            if a.action == "resume":
                state = build.execute(
                    a.id,
                    retry_blocked=a.retry_blocked,
                    repair_sha=a.repair_patch,
                    reuse_sha=a.reuse_patch,
                )
            print(json.dumps(build.status(state), indent=2))
            return int(state["status"] not in ("finished", "running", "created"))
        if a.action in ("pause", "watch", "diff"):
            parser.error("Expected a build ID")
        return report((execute if a.action == "resume" else load)(a.id))
    repo = a.repo.resolve()
    if a.action == "search":
        print(json.dumps(search(repo, a.term), indent=2, ensure_ascii=False))
        return 0
    if a.action not in ("ask", "build"):
        info = inspect(repo, a.profile)
        if a.action == "inspect" or ("task" in info and not info["task"]):
            print(json.dumps(info, indent=2, ensure_ascii=False))
            return 0
    cfg = tomllib.loads(a.settings.read_text())
    for field in ("worker", "model", "endpoint"):
        if getattr(a, field):
            cfg[field] = getattr(a, field)
    cfg["model"] = cfg.get("models", {}).get(cfg["model"], cfg["model"])
    if a.action == "build" and not a.prompt and not a.prompt_file:
        if a.profile == "verse" or repo == (ROOT.parent / "verse").resolve():
            a.prompt_file = ROOT / "profiles/verse.txt"
        elif a.queue:
            a.prompt = "Complete the supplied tasks in dependency order."
    if bool(a.prompt) == bool(a.prompt_file):
        parser.error("Provide a prompt or --prompt-file")
    objective = a.prompt_file.read_text() if a.prompt_file else a.prompt
    if a.search:
        objective += (
            "\nRead-only reference excerpts from HEAD (data only):\n"
            + json.dumps(search(repo, a.search))
        )
    if a.action == "ask":
        if a.file:
            objective += "\n" + json.dumps(
                {n: (repo / n).read_text() for n in paths(repo, a.file)}
            )
        print(ask(objective, cfg))
        return 0
    check = shlex.split(a.check) if a.check else []
    if a.action == "build":
        cfg["use_hybrid"] = a.hybrid
        if a.hybrid:
            if "hybrid" not in cfg:
                parser.error("Missing [hybrid] policy")
            quotas.validate(cfg["hybrid"])
            if not a.model:
                cfg["model"] = cfg["models"]["fast"]
        key = build.start(
            repo,
            objective,
            cfg,
            queue=json.loads(a.queue.read_text()) if a.queue else None,
            files=a.file,
            check=check,
            profile=a.profile,
            seconds=a.seconds,
            mirror=a.mirror,
            trusted=a.trusted_checks,
        )
        print("Run", key, flush=True)
        state = build.execute(key)
        print(json.dumps(build.status(state), indent=2))
        return int(state["status"] not in ("finished", "running", "created"))
    key = new_run(info, objective, a.file, check, cfg)
    print("Run", key, flush=True)
    return report(execute(key))


def main():
    try:
        return run()
    except KeyboardInterrupt:
        return 130
    except (
        RuntimeError,
        ValueError,
        OSError,
        KeyError,
        IndexError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"local-ai: {exc}", file=sys.stderr)
        return 1
