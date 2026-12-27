"""Top-level CLI for nightshift."""

import argparse
import json
import subprocess
import sys

from . import engine, frontier, splash, storage


def run(argv=None):
    parser = argparse.ArgumentParser(
        prog="nightshift",
        description="Single-worker coding assignment lifecycle manager for local Splash + Frontier QA",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    frontier.register(sub)

    p_probe = sub.add_parser("probe", help="Verify local Splash server and active model readiness")
    p_probe.add_argument("--endpoint", default=splash.DEFAULT_ENDPOINT)
    p_probe.add_argument("--model", default=None, help="Profile name or full Splash model ID")

    p_models = sub.add_parser("models", help="List available Splash model profiles and active selection")
    p_models.add_argument("--endpoint", default=splash.DEFAULT_ENDPOINT)

    p_switch = sub.add_parser("switch", help="Switch active local Splash model profile")
    p_switch.add_argument("name", choices=list(splash.PROFILES))
    p_switch.add_argument("--restart", action="store_true",
                          help="Stop current Splash server on port 8000 and start the selected model")
    p_switch.add_argument("--port", type=int, default=8000)

    p_status = sub.add_parser("status", help="Show JSON (or --human) status for a run")
    p_status.add_argument("id")
    p_status.add_argument("--human", action="store_true")

    p_watch = sub.add_parser("watch", help="Stream live status for a run")
    p_watch.add_argument("id")

    p_pause = sub.add_parser("pause", help="Request pause at the next phase boundary")
    p_pause.add_argument("id")

    p_resume = sub.add_parser("resume", help="Resume a stopped or paused run")
    p_resume.add_argument("id")
    p_resume.add_argument("--continue-order", metavar="TNN")

    p_resolve = sub.add_parser("resolve", help="Resolve an escalated run with an owner decision")
    p_resolve.add_argument("id")
    p_resolve.add_argument("--decision")
    p_resolve.add_argument("--renew", action="store_true")

    p_attach = sub.add_parser("attach", help="Attach to the active OpenCode session")
    p_attach.add_argument("id")

    p_diff = sub.add_parser("diff", help="Show the git diff on a run's private branch")
    p_diff.add_argument("id")

    p_clean = sub.add_parser("clean", help="Reclaim disk space in .runs/ (QA clones, build caches, old finished runs)")
    p_clean.add_argument("--dry-run", action="store_true", help="Report what would be cleaned without deleting")
    p_clean.add_argument("--max-gb", type=float, default=storage.DEFAULT_MAX_RUNS_GB,
                         help=f"Target .runs/ size budget in GB (default: {storage.DEFAULT_MAX_RUNS_GB:g})")
    p_clean.add_argument("--keep", type=int, default=storage.DEFAULT_KEEP_RUNS,
                         help=f"Always keep the newest N runs (default: {storage.DEFAULT_KEEP_RUNS})")
    p_clean.add_argument("--include-stopped", action="store_true", help="Also prune old stopped runs")
    p_clean.add_argument("--include-legacy", action="store_true", help="Also prune legacy non-batch folders")

    args = parser.parse_args(argv)

    if args.action == "frontier":
        return frontier.run(args)
    if args.action == "probe":
        print(json.dumps(splash.probe(args.model, endpoint=args.endpoint), indent=2))
        return 0
    if args.action == "models":
        print(json.dumps(splash.list_profiles(endpoint=args.endpoint), indent=2))
        return 0
    if args.action == "switch":
        print(json.dumps(splash.switch(args.name, restart=args.restart, port=args.port), indent=2))
        return 0
    if args.action == "status":
        return frontier.show_status(engine.run_folder(args.id), human_format=args.human)
    if args.action == "watch":
        return frontier.show_status(engine.run_folder(args.id), watch=True)
    if args.action == "pause":
        folder = engine.run_folder(args.id)
        (folder / "pause").touch()
        print("Pause requested at next phase boundary:", folder.name)
        return 0
    if args.action == "resume":
        ns = argparse.Namespace(
            plan=None, contract=None, revision=None, check=[],
            resume=args.id, status=None, watch=None, pause=None, resolve=None, attach=None,
            run=False, prepare=False, human=False, decision=None, renew=False,
            continue_order=args.continue_order,
        )
        return frontier.run(ns)
    if args.action == "resolve":
        folder = engine.run_folder(args.id)
        state = engine.resolve(folder, args.decision, args.renew)
        from . import usage
        print(json.dumps(usage.summary(folder, state), indent=2))
        return 0
    if args.action == "attach":
        return engine.attach(engine.run_folder(args.id))
    if args.action == "diff":
        folder = engine.run_folder(args.id)
        state = json.loads((folder / "batch.json").read_text())
        return subprocess.call(
            ["git", "-C", str(folder / "repo"), "diff", "--no-ext-diff", state["base"], "HEAD"]
        )
    if args.action == "clean":
        report = storage.clean(
            max_gb=args.max_gb,
            keep=args.keep,
            include_stopped=args.include_stopped,
            include_legacy=args.include_legacy,
            dry_run=args.dry_run,
        )
        print(json.dumps(report, indent=2))
        return 0
    return 1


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
        print(f"nightshift: {exc}", file=sys.stderr)
        return 1
