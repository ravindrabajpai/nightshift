"""Run externally planned Markdown work orders through the local Splash worker and QA loop."""

import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from . import dashboard, engine, splash, usage


@contextlib.contextmanager
def splash_server(folder, port, name, command):
    """Reuse an already-running local Splash server, or launch one for this run."""
    def ready():
        try:
            with urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=5) as resp:
                ids = [m["id"] for m in json.load(resp)["data"]]
        except URLError:
            return False
        if name not in ids:
            raise RuntimeError(f"Unexpected model at port {port}: {ids}")
        return True

    if ready():
        print("Reusing Splash server:", name, flush=True)
        yield
        return
    with (folder / f"splash-{port}.log").open("w") as log:
        proc = subprocess.Popen(
            command, cwd=folder, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
        )
        try:
            for _ in range(150):
                if proc.poll() is not None:
                    raise RuntimeError(f"Splash exited early. See {log.name}")
                if ready():
                    break
                time.sleep(2)
            else:
                raise TimeoutError(f"Timed out waiting for Splash to serve {name}")
            yield
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGINT)
                try:
                    proc.wait(30)
                except subprocess.TimeoutExpired:
                    print("Splash server still exiting:", proc.pid)


def parse_orders(source):
    """Split a Markdown plan into shared preamble and consecutive work orders (## T01 · ...)."""
    headings = []
    fence = None
    offset = 0
    for line in source.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
        elif marker:
            fence = marker[1]
        elif re.match(r"^#{2,3}\s+(?:T\d|Task\b)", line):
            m = re.match(
                r"^#{2,3}[ \t]+(?:T(\d+)|Task[ \t]+(\d+)|Task:)[ \t]*[·:—-]?[ \t]+(\S.*)", line
            )
            number = len(headings) + 1
            if not m or int(m[1] or m[2] or number) != number:
                raise ValueError(f"Expected consecutive task heading T{number:02}: {line.strip()}")
            headings.append((offset, offset + len(line)))
        offset += len(line)
    if not headings or fence:
        raise ValueError("Expected Markdown work orders (## T01 · Result) and closed fences")
    tasks = []
    for i, (start_idx, body_idx) in enumerate(headings):
        end_idx = headings[i + 1][0] if i + 1 < len(headings) else len(source)
        if not source[body_idx:end_idx].strip():
            raise ValueError(f"Empty work order T{i + 1:02}")
        tasks.append(source[start_idx:end_idx].strip())
    return source[: headings[0][0]].strip(), tasks


def load_plan(args):
    source = args.plan.read_text()
    shared, orders = parse_orders(source)
    contract = args.contract.read_text().strip() if args.contract else shared
    if not contract:
        raise ValueError("Put the acceptance contract before T01 or provide --contract")
    if not args.revision or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", args.revision):
        raise ValueError("Provide the full reviewed commit SHA with --revision")
    if args.timeout < 1 or (
        args.planner_seconds is not None and not 0 <= args.planner_seconds < float("inf")
    ):
        raise ValueError("Invalid time setting")
    checks = [shlex.split(x) for x in args.check]
    if not checks or not all(checks):
        raise ValueError("Supply at least one trusted --check command")
    profile_path = getattr(args, "profile", None)
    if profile_path is None:
        model_choice = getattr(args, "model", None)
        if getattr(args, "mistral_nano", False) and not model_choice:
            model_choice = "mistral-nano"
        profile_path = splash.profile_path(model_choice)
    config = json.loads(profile_path.read_text())
    return dict(
        revision=args.revision,
        checks=checks,
        implementation=config["model"],
        opencode_config=config,
        qa=getattr(args, "qa_model", None) or "claude-opus-5-5",
        timeout=args.timeout,
        author=args.author,
        planner_seconds=args.planner_seconds,
        contract=contract,
        shared=shared if args.contract else "",
        orders=orders,
        markdown=source,
    )


def find_tools(plan):
    """Fail fast if opencode, claude, or any check binary is missing from PATH."""
    if not shutil.which("opencode"):
        os.environ["PATH"] += os.pathsep + str(Path.home() / ".opencode/bin")
    needed = ["opencode", "claude", *(c[0] for c in plan["checks"])]
    missing = sorted({t for t in needed if not shutil.which(t)})
    if missing:
        raise ValueError(f"Not found on PATH: {', '.join(missing)}.")


def register(sub):
    p = sub.add_parser("frontier", help="Preview, run, monitor, or recover a Markdown work-order plan")
    p.add_argument("--plan", type=Path, help="Approved Markdown plan with ## T01 · ... headings")
    p.add_argument("--contract", type=Path, help="Separate acceptance brief for QA and worker")
    p.add_argument("--repo", type=Path, default=Path.cwd(), help="Clean target Git repository")
    p.add_argument("--revision", help="Full SHA of the reviewed HEAD commit")
    p.add_argument("--author", default="frontier", help="Planner label for reporting")
    p.add_argument("--planner-seconds", type=float)
    p.add_argument("--check", action="append", default=[], help="Trusted verification command (repeatable)")
    p.add_argument("--timeout", type=int, default=7200, help="Per-step timeout in seconds")
    p.add_argument("--model", choices=list(splash.PROFILES),
                   help="Named Splash model profile (overrides active default for this run)")
    p.add_argument("--profile", type=Path, default=None,
                   help="Custom OpenCode provider profile JSON (overrides --model)")
    p.add_argument("--qa-model", default="claude-opus-5-5", help="Claude model for independent QA")
    p.add_argument("--mistral-nano", action="store_true",
                   help="Alias for --model mistral-nano")
    p.add_argument("--continue-order", metavar="TNN",
                   help="With --resume, continue reviewed partial edits from a confirmation stop")
    p.add_argument("--human", action="store_true", help="Human-readable status output")
    p.add_argument("--decision", help="Owner clarification for --resolve")
    p.add_argument("--renew", action="store_true", help="With --resolve, authorize another 4-round cycle")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--run", action="store_true", help="Authorize execution, QA, and repairs")
    group.add_argument("--prepare", action="store_true", help="Create private clone without running agents")
    group.add_argument("--resume", metavar="ID", help="Resume a stopped or paused run")
    group.add_argument("--status", metavar="ID", help="Print JSON (or --human) run status")
    group.add_argument("--watch", metavar="ID", help="Stream human-readable status until completion")
    group.add_argument("--pause", metavar="ID", help="Request pause at the next phase boundary")
    group.add_argument("--resolve", metavar="ID", help="Resolve an escalated run")
    group.add_argument("--attach", metavar="ID", help="Attach to the active OpenCode session")


def show_status(folder, *, human_format=False, watch=False):
    while True:
        state = json.loads((folder / "batch.json").read_text())
        data = usage.summary(folder, state)
        print(usage.human(data) if (watch or human_format) else json.dumps(data, indent=2), flush=True)
        if not watch or state["status"] not in {"running", "ready"}:
            return 0
        try:
            time.sleep(5)
        except KeyboardInterrupt:
            return 0


def run(args):
    if args.continue_order and not args.resume:
        raise ValueError("--continue-order requires --resume")
    if (args.decision is not None or args.renew) and not args.resolve:
        raise ValueError("--decision and --renew require --resolve")

    if args.pause:
        folder = engine.run_folder(args.pause)
        (folder / "pause").touch()
        print("Pause requested at next phase boundary:", folder.name)
        return 0
    if args.attach:
        return engine.attach(engine.run_folder(args.attach))
    if args.resolve:
        folder = engine.run_folder(args.resolve)
        state = engine.resolve(folder, args.decision, args.renew)
        print(json.dumps(usage.summary(folder, state), indent=2))
        return 0

    key = args.resume or args.status or args.watch
    if key:
        folder = engine.run_folder(key)
        if args.status or args.watch:
            return show_status(folder, human_format=args.human, watch=bool(args.watch))
        if args.plan or args.contract or args.revision or args.check:
            raise ValueError("Resume uses the saved plan and checks")
        state = json.loads((folder / "batch.json").read_text())
        plan = state["plan"]
        recoverable = (
            state["phase"] == "implementation"
            and bool(state.get("history"))
            and bool(state["history"][-1].get("execution"))
        )
        if state["status"] in ("escalated", "finished") or (
            state["status"] == "running" and not recoverable
        ):
            raise ValueError(f"Run is {state['status']}. Inspect status first.")
    else:
        if not args.plan:
            raise ValueError("Supply --plan or one of --status/--watch/--resume/--pause/--resolve")
        plan = load_plan(args)
        repo = args.repo.resolve()
        engine.validate(repo, plan)
        print("Repository", repo, plan["revision"], flush=True)
        print("Worker", plan["implementation"], "→ QA", plan["qa"], flush=True)
        for i, order in enumerate(plan["orders"], 1):
            print(f"T{i:02}", order.splitlines()[0], len(order.split()), "words")
        print("Checks", plan["checks"])
        if not (args.run or args.prepare):
            print("Preview only. No agents started.")
            return 0
        folder = engine.start(repo, plan)

    print("Run", folder.name, "Dashboard", folder / "index.html", flush=True)
    if args.prepare:
        return 0

    manager = contextlib.nullcontext()
    if plan["implementation"].startswith("splash/") and (not key or state["phase"] != "checks"):
        find_tools(plan)
        name, cmd = splash.serve_command(plan["implementation"])
        manager = splash_server(folder, 8000, name, cmd)
    with manager:
        state = engine.execute(folder, continue_order=args.continue_order)
    try:
        report = usage.summary(folder, state)
    except Exception as exc:
        dashboard.report_error(folder, exc)
        report = {"run": folder.name, "status": state["status"], "phase": state["phase"]}
    print(json.dumps(report, indent=2))
    return int(state["status"] != "finished")
