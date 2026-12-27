"""Sequential single-worker lifecycle engine: implementation, QA, repairs, recovery, and gates."""

import fcntl
import json
import re
import shutil
import subprocess
import time
import uuid
from html import escape
from pathlib import Path

from . import dashboard, decisions, evidence, process, prompt, storage, usage
from .git_ops import RUNS, digest, git, private_head, verify_workspace, write


def run_folder(key):
    if not re.fullmatch(r"batch-[0-9a-f]{12}", key):
        raise ValueError("Expected a batch ID (batch-<12 hex chars>)")
    folder = RUNS / key
    if not (folder / "batch.json").is_file():
        raise ValueError(f"Unknown run ID: {key}")
    return folder


def save(folder, state):
    write(folder / "batch.json", json.dumps(state, indent=2))
    try:
        dashboard.render(folder, state)
    except Exception as exc:
        dashboard.report_error(folder, exc)


def validate(repo, plan):
    if git(repo, "rev-parse", "HEAD") != plan["revision"]:
        raise ValueError("Plan revision differs from HEAD. Review the plan first.")
    if git(repo, "status", "--porcelain"):
        raise ValueError("Start from a clean project checkout")
    if not plan.get("orders"):
        raise ValueError("Expected at least one work order")
    if not all(isinstance(plan.get(k), str) and plan[k] for k in ("implementation", "qa")):
        raise ValueError("Name both implementation and QA models")
    if not plan.get("checks") or any(not isinstance(c, list) or not c for c in plan["checks"]):
        raise ValueError("Provide verification commands as argument arrays")


def start(repo, plan):
    validate(repo, plan)
    storage.enforce_budget(RUNS)
    folder = RUNS / ("batch-" + uuid.uuid4().hex[:12])
    folder.mkdir(mode=0o700, parents=True)
    work = folder / "repo"
    mirror = folder / "local.git"
    if "opencode_config" in plan:
        # OpenCode discovers ancestor configs; keep outside the Git working tree.
        write(folder / "opencode.json", json.dumps(plan["opencode_config"], indent=2))
    git(repo, "clone", "-q", "--bare", "--no-local", str(repo), str(mirror))
    git(folder, "--git-dir", str(mirror), "remote", "remove", "origin")
    git(folder, "clone", "-q", "--no-local", str(mirror), str(work))
    validate(work, plan)
    git(work, "switch", "-qc", folder.name)
    git(work, "push", "-qu", "origin", "HEAD")
    state = dict(
        plan=plan,
        batch=1,
        round=1,
        phase="implementation",
        tasks=["feature"],
        status="ready",
        reason="",
        history=[],
        base=plan["revision"],
        session=None,
        source_repo=str(repo),
    )
    write(folder / "plan.md", plan["markdown"])
    write(folder / "contract.md", plan["contract"])
    save(folder, state)
    return folder


def next_action(state):
    if state["phase"] == "checks":
        return " ".join(state["plan"]["checks"][state.get("check_index", 0)])
    return {
        "implementation": "OpenCode · " + state["plan"]["implementation"],
        "qa": "Claude QA · " + state["plan"]["qa"],
    }.get(state["phase"], state["phase"])


def verify_gate(plan, command, repo, log, head):
    """Run one trusted verification command on the exact clean candidate commit."""
    branch = git(repo, "branch", "--show-current")
    if git(repo, "rev-parse", "HEAD") != head or git(repo, "status", "--porcelain"):
        raise ValueError("Verification requires the exact clean candidate")
    started = time.time()
    result = {
        "version": 1,
        "command": command,
        "revision": head,
        "branch": branch,
        "log": log.name,
        "started": started,
        "passed": False,
        "exit_code": None,
    }
    try:
        proc = process.invoke(command, repo, plan.get("timeout", 7200), log)
        result["exit_code"] = proc.get("exit_code") if isinstance(proc, dict) else 0
        if (
            git(repo, "branch", "--show-current") != branch
            or git(repo, "rev-parse", "HEAD") != head
            or git(repo, "status", "--porcelain")
        ):
            raise ValueError("Verification changed the candidate")
        result["passed"] = True
    finally:
        result.update(ended=time.time(), seconds=time.time() - started)
        write(log.with_suffix(".gate.json"), json.dumps(result))
    return result


def candidate(repo, state):
    head = git(repo, "rev-parse", "HEAD")
    if git(repo, "status", "--porcelain") or head == state["base"]:
        raise ValueError("Expected a clean, committed candidate")
    git(repo, "merge-base", "--is-ancestor", state["base"], head)
    return head


def reviewed_continuation(folder, state, order):
    """Validate explicit recovery of an interrupted order from its saved OpenCode transcript."""
    previous = state["history"][-1] if state["history"] else {}
    execution = previous.get("execution") or {}
    cut_off = ((execution.get("process") or {}).get("launcher_exit") or 0) < 0 and not (
        execution.get("errors") or execution.get("identity_conflict")
    )
    session = execution.get("session") if cut_off else state.get("session")
    if (
        state["phase"] != "implementation"
        or state["status"] not in ("stopped", "paused")
        or not session
        or order != prompt.order_name(state)
        or previous.get("order") != order
        or state.get("findings")
        or previous.get("result") not in (None, "confirmation")
    ):
        raise ValueError("Expected the interrupted current order and its saved session")
    verify_workspace(folder)
    repo = folder / "repo"
    if git(repo, "rev-parse", "HEAD") != state.get("order_head", state["base"]):
        raise ValueError("Checkpoint changed since the interrupted order")
    packet = state["plan"]["orders"][state.get("cursor", 0)]
    targets = re.search(r"<target_files><!\[CDATA\[(.*?)\]\]></target_files>", packet, re.S)
    if targets:
        allowed = set(re.findall(r"^(?:create|extend|edit) (\S+)", targets[1], re.M))
        changed = set(git(repo, "diff", "--no-renames", "--name-only", "HEAD").splitlines())
        changed.update(git(repo, "ls-files", "--others", "--exclude-standard").splitlines())
        if changed - allowed:
            raise ValueError("Unexpected partial edits outside the interrupted order")
    log = folder / (previous["step"] + ".log")
    if cut_off:
        if process.held(log.with_suffix(".lease")):
            raise ValueError("The interrupted worker is still running")
        state["session"] = session
        return
    parsed = evidence.OpenCode(session=state["session"]).read(log, final=True)
    try:
        prompt.parse_worker_response(parsed, dict(state))
    except prompt.ConfirmationRequested:
        return
    raise ValueError("The interrupted session did not end in a confirmation question")


def ask_verdict(folder, state, entry, parsed):
    """Ask the same OpenCode session once for a forgotten verdict on a clean, pushed commit."""
    repo = folder / "repo"
    missing = ValueError("Missing report or invalid final verdict")
    head = git(repo, "rev-parse", "HEAD")

    def delivered():
        verify_workspace(folder)
        return (
            git(repo, "rev-parse", "HEAD") == head == private_head(folder)
            and not git(repo, "status", "--porcelain")
        )

    if not parsed.session or head == entry["execution"]["base"] or not delivered():
        raise missing
    print("The report has no verdict. Asking the same session for it once.", flush=True)
    log = folder / (entry["step"] + "-verdict.log")
    process.invoke(
        [
            "opencode", "run", "--model", state["plan"]["implementation"],
            "--format", "json", "--session", parsed.session,
            "Your last report has no final verdict. Do not change files or run commands. Reply with "
            "one word alone. READY if this work order is complete, every required check passed and "
            "nothing is unresolved. Otherwise BLOCKED.",
        ],
        repo,
        600,
        log,
    )
    answer = evidence.OpenCode(session=parsed.session).read(log, final=True)
    if (
        answer.mixed
        or answer.errors
        or answer.notes["conflicting_event"]
        or answer.notes[evidence.Fault.MALFORMED]
        or not delivered()
    ):
        raise missing
    entry["verdict_asked"] = True
    return prompt.parse_report(parsed.text + "\n" + answer.text.strip(), {"READY", "BLOCKED"})


def reconcile_result(folder, state, entry, parsed, failure=None):
    """Recover a post-commit interruption when the candidate was cleanly pushed to local.git."""
    repo = folder / "repo"
    execution = entry["execution"]
    accepted_faults = {evidence.Fault.TRANSIENT, evidence.Fault.TIMEOUT}
    if (
        parsed.mixed
        or any(f not in accepted_faults for f in parsed.errors)
        or parsed.notes["conflicting_event"]
        or parsed.notes[evidence.Fault.MALFORMED]
    ):
        raise ValueError("Interrupted OpenCode result requires review") from failure
    report, verdict = prompt.parse_report(parsed.text, {"READY", "BLOCKED"})
    verify_workspace(folder)
    head = git(repo, "rev-parse", "HEAD")
    if (
        verdict != "READY"
        or not parsed.session
        or not execution["clean"]
        or head == execution["base"]
        or head != execution["candidate"]
    ):
        raise ValueError("Interrupted order has no unambiguous committed candidate") from failure
    git(repo, "merge-base", "--is-ancestor", execution["base"], head)
    if private_head(folder) != head:
        raise ValueError("Interrupted candidate was not delivered to the private origin")
    for i, command in enumerate(state["plan"]["checks"]):
        gate = verify_gate(state["plan"], command, repo, folder / f"{entry['step']}-recovery-{i}.log", head)
        entry.setdefault("gates", []).append(gate)
    state["session"] = parsed.session
    execution["recovery"] = "verified_post_commit_interruption"
    return report, verdict


def recover(folder, state):
    """Reconcile an interrupted implementation attempt before launching a new worker."""
    if state["phase"] != "implementation" or not state["history"]:
        return
    entry = state["history"][-1]
    execution = entry.get("execution")
    if not execution or entry.get("result"):
        return
    log = folder / (entry["step"] + ".log")
    if process.held(log.with_suffix(".lease")):
        raise ValueError("Interrupted worker still holds its launch lease")
    repo = folder / "repo"
    verify_workspace(folder)
    head = git(repo, "rev-parse", "HEAD")
    clean = not git(repo, "status", "--porcelain")
    outcome = log.with_suffix(".outcome.json")
    proc = json.loads(outcome.read_text()) if outcome.is_file() else None
    if head == execution["base"] and clean and (
        not log.is_file() or (proc or {}).get("status") == "launch_failed"
    ):
        entry["result"] = "interrupted_before_launch"
        return
    parsed = evidence.OpenCode(session=state.get("session")).read(log, final=True)
    execution.update(parsed.snapshot(), candidate=head, clean=clean, process=proc)
    try:
        report, verdict = reconcile_result(folder, state, entry, parsed)
    except prompt.MissingVerdict:
        if parsed.errors or (proc or {}).get("exit_code") != 0:
            raise
        report, verdict = ask_verdict(folder, state, entry, parsed)
    record_result(folder, state, report, verdict)
    save(folder, state)


def record_result(folder, state, report, verdict):
    repo = folder / "repo"
    entry = state["history"][-1]
    stem = entry["step"]
    state.pop("resolved_head", None)
    entry["result"] = verdict
    entry["revision"] = git(repo, "rev-parse", "HEAD")
    state["report"] = report
    state["last"] = stem + ".html"
    body = f'<p>{verdict} · {entry["revision"]}</p><article><pre>{escape(report)}</pre></article>'
    if verdict == "BLOCKED" or (verdict == "FAIL" and state["round"] == 4):
        state.update(status="escalated", reason="Owner intervention required. See " + state["last"])
        body += decisions.form(folder.name, verdict == "FAIL")
    elif verdict == "READY":
        dashboard.present(folder, state["last"], stem, body)
        if not state.get("findings"):
            verify_workspace(folder)
            head = entry["revision"]
            prior = state.get("order_head", state["base"])
            if head == prior or git(repo, "status", "--porcelain"):
                raise ValueError("Expected a clean new commit for this work order")
            git(repo, "merge-base", "--is-ancestor", prior, head)
            cursor = state.get("cursor", 0) + 1
            if cursor < len(state["plan"]["orders"]):
                state.update(cursor=cursor, order_head=head, session=None)
                return
        head = candidate(repo, state)
        if state.get("findings") and head == state["candidate"]:
            raise ValueError("Repair returned the unchanged candidate")
        state.update(candidate=head, phase="qa", implementation_report=report)
        return
    elif verdict == "FAIL":
        state["session"] = None
        state.update(round=state["round"] + 1, phase="implementation", findings=report)
    else:
        state["phase"] = "checks"
    dashboard.present(folder, state["last"], stem, body)


def step(folder, state, *, continuation=0):
    repo = folder / "repo"
    plan = state["plan"]
    phase = state["phase"]
    timeout = plan.get("timeout", 7200)
    stem = f'{state["batch"]:02}-{state["round"]}-{len(state["history"]):03}-{phase}'
    entry = {"step": stem, "action": next_action(state), "started": time.time()}
    if phase == "implementation":
        entry["order"] = "repair" if state.get("findings") else prompt.order_name(state)
        if continuation:
            entry["continuation"] = continuation
    print(f"Round {state['round']}/4 · {entry['action']}", flush=True)
    state["history"].append(entry)
    save(folder, state)
    verify_workspace(folder)

    if phase != "implementation" and candidate(repo, state) != state["candidate"]:
        raise ValueError("Candidate changed after handoff")
    if phase == "implementation":
        expected = state.get("resolved_head") or (
            state.get("candidate") if state.get("findings") else state.get("order_head", state["base"])
        )
        if continuation:
            prior = state["history"][-2].get("confirmation_head", expected)
            git(repo, "merge-base", "--is-ancestor", expected, prior)
            expected = prior
        elif git(repo, "status", "--porcelain"):
            raise ValueError("Review uncommitted changes before resuming this order")
        if expected and git(repo, "rev-parse", "HEAD") != expected:
            raise ValueError("Candidate changed since QA or owner resolution. Review before continuing.")

    if phase == "checks":
        journal_path = folder / f"promotion-{state['batch']:02}.json"
        expected_promo = {
            "version": 1,
            "revision": state["candidate"],
            "branch": folder.name,
            "commands": plan["checks"],
        }
        previous = json.loads(journal_path.read_text()) if journal_path.is_file() else None
        if previous != expected_promo or private_head(folder) != state["candidate"]:
            for i in range(state.get("check_index", 0), len(plan["checks"])):
                command = plan["checks"][i]
                print("Checking", *command, flush=True)
                gate = verify_gate(plan, command, repo, folder / f"{stem}-{i}.log", state["candidate"])
                entry.setdefault("gates", []).append(gate)
                if i + 1 < len(plan["checks"]):
                    state["check_index"] = i + 1
            if candidate(repo, state) != state["candidate"]:
                raise ValueError("Checks changed the candidate")
            verify_workspace(folder)
            write(journal_path, json.dumps(expected_promo))
            git(repo, "push", "-q", "origin", f"{state['candidate']}:refs/heads/{folder.name}")
        storage.clean_build_artifacts(repo)
        state.pop("check_index", None)
        entry["result"] = "verified"
        state.update(status="finished", phase="UAT", reason="Ready for owner review and UAT")
        return

    qa = phase == "qa"
    assignment = prompt.build_brief(folder, state, stem + "-assignment")
    if len(assignment.encode()) > 100000:
        raise ValueError("Handoff exceeds the 100 KB limit. Review the report.")
    output = folder / (stem + ".log")

    if qa:
        work = folder / (stem + "-copy")
        try:
            git(folder, "clone", "-q", "--no-local", str(repo), str(work))
            git(work, "remote", "remove", "origin")
            if git(work, "rev-parse", "HEAD") != state["candidate"]:
                raise ValueError("QA copy mismatch")
            command = process.claude_qa_argv(plan["qa"])
            process.invoke([*command, assignment], work, timeout, output)
            report, verdict = prompt.parse_qa_response(output.read_text(), state)
        finally:
            storage.remove_tree(work)
    else:
        command = ["opencode", "run", "--model", plan["implementation"], "--format", "json"]
        if state["session"] and continuation:
            command += ["--session", state["session"]]
            assignment = (
                "Continue the same unfinished assignment in this checkout. "
                "Inspect the existing diff and keep completed edits. No additional "
                "permissions are granted. Complete only the approved work.\n" + assignment
            )
        else:
            state["session"] = None
        entry["execution"] = {
            "version": 1,
            "run": folder.name,
            "task": entry.get("order"),
            "round": state["round"],
            "attempt": stem,
            "base": git(repo, "rev-parse", "HEAD"),
            "assignment": digest(assignment),
            "expected_model": plan["implementation"],
        }
        save(folder, state)
        proc_result, failed = None, None
        try:
            proc_result = process.invoke([*command, assignment], repo, timeout, output)
        except RuntimeError as exc:
            failed = exc
            outcome = output.with_suffix(".outcome.json")
            if outcome.exists():
                proc_result = json.loads(outcome.read_text())
        parsed = evidence.OpenCode(session=state["session"]).read(output, final=True)
        entry["execution"].update(
            parsed.snapshot(),
            process=proc_result,
            process_error=bool(failed),
            candidate=git(repo, "rev-parse", "HEAD"),
            clean=not git(repo, "status", "--porcelain"),
        )
        write(output.with_suffix(".evidence.json"), json.dumps(entry["execution"]))
        if failed is not None or parsed.errors:
            report, verdict = reconcile_result(folder, state, entry, parsed, failed)
        else:
            try:
                report, verdict = prompt.parse_worker_response(parsed, state)
            except prompt.MissingVerdict:
                report, verdict = ask_verdict(folder, state, entry, parsed)
    record_result(folder, state, report, verdict)


def execute(folder, *, continue_order=None):
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads((folder / "batch.json").read_text())
        continuation = 0
        if continue_order:
            reviewed_continuation(folder, state, continue_order)
            continuation = 1
        if state["status"] in ("finished", "escalated"):
            return state
        if not continue_order:
            recover(folder, state)
        state.update(status="running", reason="")
        while state["status"] == "running":
            if (folder / "pause").exists():
                (folder / "pause").unlink()
                state.update(status="paused", reason="Paused at a phase boundary")
                save(folder, state)
                break
            save(folder, state)
            before = time.monotonic()
            count = len(state["history"])
            try:
                step(folder, state, continuation=continuation)
                continuation = 0
            except prompt.ConfirmationRequested as exc:
                state["history"][-1]["result"] = "confirmation"
                state["history"][-1]["confirmation_head"] = git(folder / "repo", "rev-parse", "HEAD")
                if continuation >= 2:
                    state.update(status="stopped", reason=f"{exc} after two continuations")
                else:
                    continuation += 1
                    print(f"{exc}. Continuing the same session ({continuation}/2).", flush=True)
            except (Exception, KeyboardInterrupt) as exc:
                state.update(status="stopped", reason=str(exc) or "Interrupted")
            finally:
                if len(state["history"]) > count:
                    last = state["history"][-1]
                    last["seconds"] = round(time.monotonic() - before, 2)
                    if last["step"].endswith("-implementation"):
                        try:
                            last["worker_usage"] = usage.worker_log(folder / (last["step"] + ".log"))
                        except (OSError, ValueError):
                            pass
                save(folder, state)
        return state


def resolve(folder, decision=None, renew=False):
    """Record one owner decision or import a completed OpenCode UI reply."""
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads((folder / "batch.json").read_text())
        if state["status"] != "escalated":
            raise ValueError("Only an escalated run can be resolved")
        last = state["history"][-1]
        exhausted = last["result"] == "FAIL" and state["round"] == 4
        if exhausted != renew:
            raise ValueError("Use --renew only to authorize another cycle after four failed reviews")
        verify_workspace(folder)
        repo = folder / "repo"
        ui = decisions.continuation(folder, state)
        if ui and ui["busy"]:
            raise ValueError("OpenCode is working in the UI. Wait for it to finish before resolving.")
        git(repo, "merge-base", "--is-ancestor", last["revision"], "HEAD")
        if git(repo, "status", "--porcelain"):
            raise ValueError("Review and finish uncommitted work in the private checkout first")
        if state["phase"] == "qa" and candidate(repo, state) != state["candidate"]:
            raise ValueError("Candidate changed since QA")
        stem = f'{state["batch"]:02}-{state["round"]}-{len(state["history"]):03}'
        state.update(status="paused", reason="Owner decision recorded. Resume with --resume.")
        if ui:
            decision = decision or ui["decision"]
            try:
                report, verdict = prompt.parse_report(ui["text"], {"READY", "BLOCKED"})
            except ValueError:
                if not decision or not decision.strip():
                    raise ValueError("Provide the owner decision with --decision")
                state["reason"] = "No final UI verdict. Next step continues the same OpenCode session."
            else:
                state["history"].append(
                    dict(step=stem + "-ui", started=ui["started"], seconds=ui["seconds"], action="OpenCode UI")
                )
                record_result(folder, state, report, verdict)
                if verdict == "READY":
                    state["reason"] = "OpenCode UI handoff imported. Next step is independent QA."
        if decision is None:
            print("Review", folder / state["last"])
            try:
                decision = input("Owner decision (blank cancels): ")
            except EOFError:
                decision = ""
        if not decision.strip():
            raise ValueError("No owner decision. Escalation unchanged.")
        if renew:
            state["session"] = None
            state.update(phase="implementation", findings=state["report"], round=1)
        if state["status"] == "paused" and state["phase"] == "implementation":
            state["resolved_head"] = git(repo, "rev-parse", "HEAD")
        state.setdefault("decisions", []).append(decision.strip())
        body = (
            f'<p>Regarding <a href="{last["step"]}.html">{last["step"]}</a> '
            f'at {last["revision"]}</p><pre>{escape(decision.strip())}</pre>'
        )
        dashboard.present(folder, stem + "-owner.html", "Owner decision", body)
        save(folder, state)
        return state


def attach(folder):
    """Open the currently running OpenCode session in the user's terminal."""
    state = json.loads((folder / "batch.json").read_text())
    if state["status"] != "running" or state["phase"] != "implementation":
        raise ValueError(f"No active OpenCode implementation ({state['status']}, {state['phase']})")
    history = state["history"]
    waiting = "OpenCode has not reported a session yet. Retry attach in a few seconds."
    if not history or "seconds" in history[-1]:
        raise ValueError(waiting)
    stem = f'{state["batch"]:02}-{state["round"]}-{len(history) - 1:03}-implementation'
    log = folder / (stem + ".log")
    if history[-1]["step"] != stem or not log.is_file():
        raise ValueError(waiting)
    with log.open(encoding="utf-8", errors="replace") as events:
        for line in events:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            session = event.get("sessionID") if isinstance(event, dict) else None
            if isinstance(session, str) and re.fullmatch(r"ses_[A-Za-z0-9_-]+", session):
                if state.get("session") not in (None, session):
                    raise ValueError("OpenCode session differs from the saved session")
                executable = shutil.which("opencode") or shutil.which(
                    str(Path.home() / ".opencode/bin/opencode")
                )
                if not executable:
                    raise ValueError("OpenCode not found. Check your terminal PATH.")
                return subprocess.run([executable, "--session", session], cwd=folder / "repo").returncode
    raise ValueError(waiting)
