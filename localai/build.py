"""Autonomous branch builder with durable per-step verification and delivery."""

import fcntl
import hashlib
import json
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from . import boards, context, editor, hybrid, runner, workers
from .projects import ROOT, git, inspect


def checkpoint(s, status=None):
    if status:
        s["status"] = status
    s["updated"] = time.time()
    folder = runner.RUNS / s["id"]
    runner.save(folder, s)
    if s["cfg"].get("use_hybrid"):
        hybrid.report(s, folder)
    lines = [
        f"Run {s['id']}  {s['status']}",
        s["branch"],
        "Verified head " + s["head"],
        s["reason"],
    ]
    for task in s["jobs"]:
        lines.append(f"{task['id']}  {task['state']}  {task.get('reason', '')[:300]}")
    for event in s["history"][-8:]:
        lines.append(
            event["commit"][:9] + "  " + event["task"] + "  " + event["summary"]
        )
    if s.get("pending"):
        lines.append("Resume delivery of " + s["pending"]["commit"])
    if s["feedback"]:
        lines.append(s["feedback"][:500])
    (folder / "handoff.txt").write_text("\n".join(lines) + "\n")


def start(
    repo,
    objective,
    cfg,
    *,
    queue=None,
    files=None,
    check=None,
    profile=None,
    seconds=3600,
    mirror=None,
    trusted=False,
):
    if seconds <= 0 or not objective.strip():
        raise ValueError("Expected a positive budget and an objective")
    verse = profile == "verse" or repo == (ROOT.parent / "verse").resolve()
    if not verse and all(
        (repo / p).exists()
        for p in ("tools/handoff.py", "docs/build.html", "docs/done.html")
    ):
        raise ValueError(
            "Verse-like checkout detected. Select --profile verse to enable the briefing."
        )
    if verse:
        if queue is not None or check or files:
            raise ValueError("Verse uses its own board and mandatory checks")
        if git(repo, "status", "--porcelain", "--", "tools/handoff.py"):
            raise ValueError("Review modified briefing script first")
        # Read the actual briefing before scheduling. Issue bodies are never worker input.
        subprocess.run(
            ["python3", "tools/handoff.py"],
            cwd=repo,
            check=True,
            timeout=30,
            stdout=subprocess.DEVNULL,
        )
    info = inspect(repo, "verse" if verse else "generic")
    if info["dirty"]:
        raise ValueError(
            "Recovery required. Inspect git status and handoff before building."
        )
    jobs = [] if verse else boards.generic(queue, objective, files or [], check)
    key = uuid.uuid4().hex[:16]
    folder = runner.RUNS / key
    folder.mkdir(mode=0o700, parents=True)
    if mirror:
        mirror = Path(mirror).resolve()
        if (
            git(mirror, "rev-parse", "--is-bare-repository") != "true"
            or Path(git(mirror, "rev-parse", "--absolute-git-dir")).resolve() != mirror
        ):
            raise ValueError("Use a dedicated local bare mirror")
    base = info["revision"]
    branch = "local-ai/" + key
    state = {
        "kind": "build",
        "id": key,
        "repo": str(repo),
        "profile": info["profile"],
        "base": base,
        "head": base,
        "source_branch": git(repo, "symbolic-ref", "--short", "HEAD"),
        "branch": branch,
        "objective": objective,
        "cfg": cfg,
        "jobs": jobs,
        "seconds": seconds,
        "mirror": str(mirror or ""),
        "trusted": trusted,
        "protected": boards.BOARD_FILES if verse else [],
        "feedback": "",
        "created": time.time(),
        "attempts": [],
        "history": [],
        "failures": 0,
        "reason": "",
    }
    git(
        repo,
        "clone",
        "-q",
        "--no-hardlinks",
        "--no-checkout",
        "--",
        str(repo),
        str(folder / "repo"),
    )
    git(folder / "repo", "remote", "remove", "origin")
    git(folder / "repo", "branch", branch, base)
    checkpoint(state, "created")
    return key


def status(s):
    return {
        k: s[k]
        for k in (
            "id",
            "status",
            "branch",
            "head",
            "reason",
            "history",
            "attempts",
            "updated",
        )
    } | {
        "uat": str(runner.RUNS / s["id"] / "UAT.md")
        if s["cfg"].get("use_hybrid")
        else None,
        "checks": s.get("checks", []),
        "frontier": s.get("frontier", []),
        "repository": str(runner.RUNS / s["id"] / "repo"),
        "tasks": [(t["id"], t["state"]) for t in s["jobs"]],
        "blockers": {
            t["id"]: t.get("reason", "see task handoff")
            for t in s["jobs"]
            if t["state"] == "blocked"
        },
    }


def validate_source(s):
    repo = Path(s["repo"])
    info = inspect(repo, s["profile"])
    if (
        info["dirty"]
        or info["revision"] != s["base"]
        or git(repo, "symbolic-ref", "--short", "HEAD") != s["source_branch"]
    ):
        raise ValueError("Source changed since start. Reconcile it before resuming.")


def check(work, argv, limit, trusted, log=None):
    if trusted:
        return workers.command(argv, work, limit, log=log)
    # Sandboxed checks have no network or home access. Use installed system tools.
    if not Path("/usr/bin/sandbox-exec").exists():
        raise ValueError(
            "macOS sandbox unavailable. Trusted builds require --trusted-checks."
        )
    path = json.dumps(str(work))
    policy = f"""(version 1)(allow default)(deny network*)(deny file-read-data (subpath "/Users")(subpath "/private/tmp")(subpath "/private/var/folders")(subpath "/Volumes"))(deny file-write*)
    (deny process-exec (subpath "/Users"))
    (allow process* sysctl-read mach-lookup file-read-metadata)
    (allow file-read* (subpath "/usr")(subpath "/private/var/db/dyld")(subpath "/private/var/db/timezone")(subpath "/System")(subpath "/Library/Developer")
      (subpath "/opt/homebrew")(subpath "/bin")(subpath "/dev")(subpath "/private/etc")
      (subpath {path}))
    (allow file-read-data (subpath {path}))
    (allow file-write* (subpath {path})(literal "/dev/null"))
    (deny file-write* (subpath {json.dumps(str(work / ".git"))}))"""
    env = {
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
        "HOME": str(work),
        "TMPDIR": str(work),
        "PYTHONDONTWRITEBYTECODE": "1",
        "LC_ALL": "C",
    }
    return workers.command(
        ["/usr/bin/sandbox-exec", "-p", policy, *argv], work, limit, env=env, log=log
    )


def handover(s, storage):
    """Reconcile pending verified commit after interruption. Publish only to a local bare mirror."""
    pending = s["pending"]
    ref = "refs/heads/" + s["branch"]
    tip = git(storage, "rev-parse", ref)
    if tip == s["head"]:
        git(storage, "update-ref", ref, pending["commit"], tip)
    elif tip != pending["commit"]:
        raise ValueError("Conflicting branch during delivery")
    if s["mirror"]:
        mirror = Path(s["mirror"])
        previous = git(mirror, "for-each-ref", "--format=%(objectname)", ref)
        expected = s["head"] if s["history"] else ""
        if previous != pending["commit"]:
            if previous != expected:
                raise ValueError("Mirror branch changed")
            git(storage, "push", "-q", str(mirror), ref + ":" + ref)
            if git(mirror, "rev-parse", ref) != pending["commit"]:
                raise ValueError("Unacknowledged mirror update")
    s["head"] = pending["commit"]
    job = next(j for j in s["jobs"] if j["id"] == pending["task"])
    action = pending["action"]
    if action == "reclaim":
        job.pop("reason", None)
        s.update(active=job["id"], planned=None, advice="")
    job["state"] = "doing" if action in ("claim", "step", "reclaim") else action
    if action == "step":
        job["cursor"] += 1
    s.pop("candidate", None)
    s.pop("lint_attempted", None)
    if action in ("step", "done"):
        s.pop("kept", None)
    s["history"].append(s.pop("pending"))
    if action == "blocked":
        job["reason"] = s["feedback"][:500]
    s.update(feedback="", failures=0, reason="", last_answer=None)
    checkpoint(s, "running")


def stage(work, names):
    git(work, "--literal-pathspecs", "add", "--", *names)
    return git(work, "write-tree")


def run_check(s, work, task, action, argv, tree, deadline):
    folder = runner.RUNS / s["id"]
    logs = folder / "checks"
    logs.mkdir(mode=0o700, exist_ok=True)
    events = s.setdefault("checks", [])
    retries = 1 if s["profile"] == "verse" and argv == ["just", "test"] else 0
    for attempt in range(retries + 1):
        limit = min(s["cfg"].get("check_timeout", 900), deadline - time.monotonic())
        if limit <= 0 or (attempt and (folder / "pause").exists()):
            raise TimeoutError("Paused at verification checkpoint")
        log = logs / f"{len(events) + 1:04}-{action}-{uuid.uuid4().hex[:8]}.log"
        event = dict(
            task=task["id"],
            action=action,
            argv=argv,
            attempt=attempt + 1,
            log=str(log),
            started=time.time(),
            result="running",
        )
        events.append(event)
        runner.save(folder, s)
        try:
            code, output = check(work, argv, limit, s["trusted"], log=log)
        except subprocess.TimeoutExpired as exc:
            event["result"] = "timeout"
            raise TimeoutError(f"Check timed out. See {log}") from exc
        except BaseException:
            event["result"] = "interrupted"
            raise
        finally:
            event["seconds"] = round(time.time() - event["started"], 2)
        event.update(code=code, result="failed" if code else "passed")
        runner.save(folder, s)
        if not code:
            return
        if code < 0 or "sandbox_apply:" in output:
            raise RuntimeError(f"Check process or sandbox failed ({code}). See {log}")
        clean = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", output)
        failures = [
            line.strip()
            for line in clean.splitlines()
            if re.search(r"FAIL|AssertionError|Error:|× |❯ .*:\d+", line)
        ]
        detail = "\n".join(failures[:6])[:900] + "\n" + clean[-1300:]
        # Playwright explains its first failure in a numbered block.
        report = re.search(r"^ +1\) \S+:\d+:\d+ .*", clean, re.M | re.S)
        if report:
            detail = report[0][:2400]
        if context.KEY.search(detail):
            detail = "Possible sensitive content. Inspect the private log."
        if attempt >= retries:
            raise ValueError(
                f"{' '.join(argv[:2])} exited {code}. See {log}\n" + detail
            )
        if (
            git(work, "write-tree") != tree
            or git(work, "diff", "--name-only")
            or git(work, "rev-parse", "HEAD") != s["head"]
        ):
            raise RuntimeError(f"Failed check changed candidate. See {log}")
        time.sleep(min(2, max(0, deadline - time.monotonic())))


def transaction(s, work, storage, task, action, names, summary, deadline):
    verse = s["profile"] == "verse"
    authored = [n for n in names if n not in s["protected"]]
    if verse:
        linked = boards.transition(work, task["id"], action, summary)
        names = names + [n for n in linked if n not in names] + boards.BOARD_FILES
    tree = stage(work, names if not verse else names[:-1])
    if verse and action in ("step", "done"):
        real = git(
            work,
            "--literal-pathspecs",
            "diff",
            "--cached",
            "--no-ext-diff",
            "--ignore-blank-lines",
            "HEAD",
            "--",
            *authored,
        )
        if not real:
            raise ValueError("Only blank lines changed. Implement the current step.")
    gates = list(task["checks"])
    if verse and action in ("step", "done"):
        gates = gates[:1] + boards.quick_gates(names) + gates[1:] + [boards.VERSE_E2E]
    for argv in gates:
        run_check(s, work, task, action, argv, tree, deadline)
        if verse and argv == boards.VERSE_GATES[0]:
            if git(work, "write-tree") != tree or git(
                work, "diff", "--name-only", "--", ".", ":!docs/generated-data.js"
            ):
                raise ValueError("Generator changed unexpected files")
            tree = stage(work, names)
        if (
            git(work, "write-tree") != tree
            or git(work, "diff", "--name-only")
            or git(work, "rev-parse", "HEAD") != s["head"]
        ):
            raise ValueError("Checks changed the candidate tree")
    changed = set(git(work, "diff", "--cached", "--name-only", "-z").split("\0")) - {""}
    if not changed or changed - set(names):
        raise ValueError("Empty or out-of-scope candidate")
    reviewer = None
    if s["cfg"].get("use_hybrid") and action in ("step", "done"):
        diff = git(
            work,
            "--literal-pathspecs",
            "diff",
            "--cached",
            "--no-ext-diff",
            "--no-textconv",
            "HEAD",
            "--",
            *authored,
        )
        if not diff:
            raise ValueError("No implementation diff to review")
        reviewer = hybrid.review(s, task, diff, deadline, gates)
    validate_source(s)
    title = task["id"] + ": " + summary
    sha = git(
        work,
        "-c",
        "user.name=local-ai",
        "-c",
        "user.email=local-ai@localhost",
        "commit-tree",
        tree,
        "-p",
        s["head"],
        "-m",
        title,
    )
    git(storage, "fetch", "-q", "--no-tags", str(work), sha)
    s["pending"] = {
        "task": task["id"],
        "action": action,
        "commit": sha,
        "tree": tree,
        "reviewer": reviewer,
        "summary": summary,
        "files": sorted(changed),
        "gates": gates,
    }
    checkpoint(s, "delivering")


def correction(base):
    return (
        "An earlier patch for this step is already applied in the supplied files. "
        "Keep it and return only the edits that fix this problem: " + base["error"]
    )


def apply_base(folder, work, base):
    """Apply the kept patch and return where each of its changes starts."""
    payload = (folder / "base.patch").read_bytes()
    if hashlib.sha256(payload).hexdigest() != base["digest"]:
        raise hybrid.Deferred("Kept patch changed. Inspect run before resuming.")
    subprocess.run(
        ["git", "apply", "--index", "-"], input=payload, cwd=work, check=True
    )
    focus, name = [], None
    for line in git(work, "diff", "--cached", "--no-ext-diff", "-U0", "HEAD").split("\n"):
        if line.startswith("+++ b/"):
            name = line[6:]
        elif name and (hunk := re.match(r"@@ -\S+ \+(\d+)", line)):
            focus.append((name, max(1, int(hunk[1]) - 10)))
            name = None
    return focus


def tick(s, folder, storage, work, deadline, retry=None):
    verse = s["profile"] == "verse"
    task = boards.next_job(s["jobs"])
    if verse:
        subprocess.run(
            ["python3", "tools/handoff.py"],
            cwd=work,
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=30,
        )
        fresh, reason = boards.verse(work, retry=retry) if retry else boards.verse(work)
        if not fresh:
            s["reason"] = reason
            return False
        if not s["trusted"]:
            raise PermissionError(
                "Verse needs Docker and local build tools. Use --trusted-checks on trusted code."
            )
        if retry:
            job = next(t for t in s["jobs"] if t["id"] == retry)
            if (
                job["state"] != "blocked"
                or task
                or job["files"] != fresh["files"]
                or job["create"] != fresh["create"]
                or job["steps"][job["cursor"] :] != fresh["steps"]
            ):
                raise ValueError("Retry task or scope changed")
            checkpoint(s, "reclaiming")
            transaction(
                s,
                work,
                storage,
                job,
                "reclaim",
                [],
                "Reclaim " + retry + " for an explicit retry",
                deadline,
            )
            return True
        if task and task["id"] != fresh["id"]:
            raise ValueError("Board and ledger disagree")
        if not task:
            task = fresh
            s["jobs"].append(task)
        else:
            task.update(
                goal=fresh["goal"],
                handoff=fresh["handoff"],
                references=fresh.get("references", {}),
            )
    if not task:
        s["reason"] = "no eligible tasks remaining"
        return False
    task.setdefault("cursor", 0)
    if task["id"] != s.get("active"):
        s.update(active=task["id"], feedback="", last_answer=None, failures=0)
        s.pop("kept", None)
    if task["state"] == "doing" and s.get("reuse"):
        s["candidate"], s["author"] = s.pop("reuse")
    checkpoint(s, "running")
    if task["state"] == "todo":
        if verse:
            transaction(
                s, work, storage, task, "claim", [], "Claim " + task["id"], deadline
            )
            return True
        task["state"] = "doing"
        checkpoint(s, "running")
    if s["failures"] > s["cfg"]["repairs"] and not s.get("lint_retry"):
        if verse:
            transaction(
                s,
                work,
                storage,
                task,
                "blocked",
                [],
                "Blocked after bounded verification attempts. Review run " + s["id"],
                deadline,
            )
        else:
            task.update(state="blocked", reason=s["feedback"])
            s.update(failures=0, feedback="", last_answer=None)
            checkpoint(s, "running")
        return True

    assisted = s["cfg"].get("use_hybrid")
    base = s.get("kept")
    if base and not s["feedback"]:
        s["feedback"] = correction(base)
    if assisted and not (s.get("candidate") or s.get("lint_retry") or base):
        hybrid.prepare(s, task, deadline)

    subscribed = (
        assisted and s["failures"] and s["failures"] == s["cfg"]["repairs"]
    )

    def call(prompt, model=None):
        cfg = s["cfg"].copy()
        if model:
            cfg["model"] = cfg.get("models", {}).get(model, model)
        cfg["timeout"] = min(cfg["timeout"], deadline - time.monotonic())
        if cfg["timeout"] <= 0:
            raise TimeoutError("Build budget reached")
        start = time.monotonic()
        response = None
        if subscribed and model is None:
            author, response = hybrid.dispatch(s, task, "repair", prompt, deadline)
            if response:
                s["author"] = author
                cfg["model"] = cfg["hybrid"]["routes"][author]["model"]
        if not response:
            s["author"] = None
            response = workers.ask(prompt, cfg)
        replies = folder / "replies"
        replies.mkdir(mode=0o700, exist_ok=True)
        reply = replies / f"{len(s['attempts']) + 1:04}.txt"
        reply.write_text(response)
        s["attempts"].append(
            {
                "task": task["id"],
                "model": cfg["model"],
                "seconds": round(time.monotonic() - start, 2),
                "chars": len(prompt),
                "reply": str(reply),
            }
        )
        checkpoint(s, "running")
        return response

    if (
        s["failures"] == s["cfg"]["repairs"]
        and s["feedback"]
        and not s.get("candidate")
        and s["cfg"].get("escalate")
    ):
        tip = call(
            "Diagnose only. No tools. " + task["goal"] + "\n" + s["feedback"],
            s["cfg"]["escalate"],
        )
        s["feedback"] += "\nDiagnosis: " + tip[:1800]
    names = []
    fixing_lint = bool(s.get("lint_retry"))
    seen = len(s.get("checks", [])), len(s.get("frontier", []))
    try:
        if s.get("candidate"):
            names, summary, digest = s["candidate"]
            payload = (folder / "pending.patch").read_bytes()
            if hashlib.sha256(payload).hexdigest() != digest:
                raise hybrid.Deferred(
                    "Saved candidate changed. Inspect run before resuming."
                )
            subprocess.run(["git", "apply", "-"], input=payload, cwd=work, check=True)
        else:
            if s.get("lint_retry"):
                digest, target, author = s["lint_retry"]
                s["lint_attempted"] = True
                payload = (folder / "pending.patch").read_bytes()
                if hashlib.sha256(payload).hexdigest() != digest:
                    raise hybrid.Deferred("Lint candidate changed")
                name = target[0]
                if not context.safe(work, name) or name in s["protected"]:
                    raise hybrid.Deferred("Unsafe lint path")
                subprocess.run(
                    ["git", "apply", "--index", "-"],
                    input=payload,
                    cwd=work,
                    check=True,
                )
                if git(
                    work, "diff", "--cached", "--name-status"
                ) != "M\t" + name or git(work, "diff", "--cached", "--summary"):
                    raise hybrid.Deferred("Expected a single modified source file")
                names = editor.repair_lint(
                    work, target, lambda prompt: call(prompt, s["cfg"]["model"])
                )
                summary = task["steps"][task["cursor"]] if task["steps"] else task["id"]
                s["author"] = author
                s.pop("lint_retry")
            else:
                focus = apply_base(folder, work, base) if base else []
                names, summary = editor.propose(
                    work,
                    folder,
                    task,
                    s,
                    call,
                    editor.FRONTIER if subscribed else editor.LOCAL,
                    focus,
                )
                if base:
                    names = sorted({*names, *base["names"]})
            if assisted:
                stage(work, names)
                payload = subprocess.check_output(
                    [
                        "git",
                        "diff",
                        "--no-ext-diff",
                        "--no-textconv",
                        "--binary",
                        "--cached",
                        "HEAD",
                    ],
                    cwd=work,
                )
                (folder / "pending.patch").write_bytes(payload)
                s["candidate"] = [names, summary, hashlib.sha256(payload).hexdigest()]
                checkpoint(s, "checking")
        action = "step" if task["cursor"] + 1 < len(task["steps"]) else "done"
        transaction(s, work, storage, task, action, names, summary, deadline)
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        was_lint = s.pop("lint_retry", None)
        candidate = s.pop("candidate", None)
        if (
            candidate
            and verse
            and not was_lint
            and s.get("checks")
            and boards.lints(s["checks"][-1]["argv"])
            and s["checks"][-1]["result"] == "failed"
        ):
            target = editor.lint_target(task, str(exc))
            if target and names == [target[0]] and not s.get("lint_attempted"):
                s["lint_attempted"] = True
                s["lint_retry"] = [candidate[2], target, s.get("author")]
        if not fixing_lint:
            s["failures"] += 1
        checks, calls = s.get("checks", [])[seen[0] :], s.get("frontier", [])[seen[1] :]
        judged = (checks and checks[-1]["result"] == "failed") or (
            calls and calls[-1]["result"] == "rejected"
        )
        if verse and candidate and judged and s.get("author"):
            payload = (folder / "pending.patch").read_bytes()
            (folder / "base.patch").write_bytes(payload)
            s["kept"] = {
                "names": candidate[0],
                "digest": candidate[2],
                "authors": [s["author"], *(base["authors"] if base else [])],
                "error": str(exc)[:2800],
            }
            s["feedback"] = correction(s["kept"])
            s["attempts"][-1]["failure"] = str(exc)[:140]
            checkpoint(s, "repair")
            return True
        previous = (
            git(
                work,
                "diff",
                "--cached",
                "--no-ext-diff",
                "--unified=1",
                "HEAD",
                "--",
                *names,
            )
            if names
            else ""
        )
        s["feedback"] = (
            "Previous candidate discarded. Retry against original step input. "
            "None of its edits are in the supplied files. Return the complete change "
            "for this step again, with the problem fixed, not only a correction. "
            + str(exc)[:2800]
        )
        if base:
            s["feedback"] = (
                correction(base)
                + "\nThe last correction was discarded: "
                + str(exc)[:1200]
            )
        elif previous:
            s["feedback"] += "\nFailed change for reference only:\n" + previous[:3500]
        if s["attempts"]:
            s["attempts"][-1]["failure"] = str(exc)[:140]
        checkpoint(s, "repair")
    return True


def reusable(s, folder, key, digest):
    """Queue the retained patch again. It repeats every check and the review."""
    if not key or not s["cfg"].get("use_hybrid"):
        raise ValueError("Patch reuse requires an explicit hybrid retry")
    payload = (folder / "pending.patch").read_bytes()
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError("No matching saved patch")
    task = next(j for j in s["jobs"] if j["id"] == key)
    names = subprocess.run(
        ["git", "apply", "--numstat", "-z", "-"],
        input=payload,
        stdout=subprocess.PIPE,
        check=True,
    ).stdout.decode()
    names = [row.split("\t", 2)[2] for row in names.split("\0") if row]
    if not names or any(
        n in s["protected"]
        or not (
            n in task["create"]
            or any(n == p or n.startswith(p.rstrip("/") + "/") for p in task["files"])
        )
        for n in names
    ):
        raise ValueError("Saved patch is outside the task scope")
    summary = task["steps"][task["cursor"]] if task["steps"] else task["id"]
    return [[names, summary, digest], s.get("author")]


def execute(key, retry_blocked=None, repair_sha=None, reuse_sha=None):
    folder = runner.RUNS / key
    storage = folder / "repo"
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        s = runner.load(key)
        if retry_blocked and (
            s["profile"] != "verse"
            or s["status"] != "blocked"
            or not s["history"]
            or s["history"][-1]["action"] != "blocked"
            or s["history"][-1]["task"] != retry_blocked
        ):
            raise ValueError("Only the last blocked Verse task can be reclaimed")
        if repair_sha:
            if not retry_blocked or not s["cfg"].get("use_hybrid"):
                raise ValueError("Patch recovery requires an explicit hybrid retry")
            job = next(j for j in s["jobs"] if j["id"] == retry_blocked)
            failed = next(
                (e for e in reversed(s["checks"]) if e["action"] in ("step", "done")),
                None,
            )
            if (
                not failed
                or failed["task"] != retry_blocked
                or not boards.lints(failed["argv"])
                or failed["result"] != "failed"
            ):
                raise ValueError("Missing failed check")
            target = editor.lint_target(
                job, Path(failed["log"]).read_text(errors="replace")
            )
            if (
                not target
                or hashlib.sha256((folder / "pending.patch").read_bytes()).hexdigest()
                != repair_sha
            ):
                raise ValueError("No matching lint candidate")
            s["lint_retry"] = [repair_sha, target, s.get("author")]
        if reuse_sha:
            if repair_sha:
                raise ValueError("Choose one patch recovery option")
            s["reuse"] = reusable(s, folder, retry_blocked, reuse_sha)
        if s["status"] == "finished":
            return s
        fingerprint = hashlib.sha256(s["repo"].encode()).hexdigest()
        with (runner.RUNS / fingerprint).open("a") as project_lock:
            fcntl.flock(project_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            s["reason"] = ""
            deadline = time.monotonic() + s["seconds"]
            (folder / "pause").unlink(missing_ok=True)
            try:
                while True:
                    validate_source(s)
                    if "pending" in s:
                        handover(s, storage)
                    if (
                        git(storage, "rev-parse", "refs/heads/" + s["branch"])
                        != s["head"]
                    ):
                        raise ValueError("Unexpected branch movement")
                    if (folder / "pause").exists() or time.monotonic() >= deadline:
                        s["reason"] = "pause requested or time budget reached"
                        checkpoint(s, "paused")
                        return s
                    with tempfile.TemporaryDirectory(prefix="local-ai-step-") as tmp:
                        work = Path(tmp).resolve() / "work"
                        git(
                            storage,
                            "clone",
                            "-q",
                            "--no-checkout",
                            "--no-hardlinks",
                            "--",
                            str(storage),
                            str(work),
                        )
                        git(work, "remote", "remove", "origin")
                        git(work, "checkout", "-q", "--detach", s["head"])
                        result = tick(s, folder, storage, work, deadline, retry_blocked)
                        retry_blocked = None
                        if not result:
                            incomplete = any(t["state"] != "done" for t in s["jobs"])
                            checkpoint(s, "blocked" if incomplete else "finished")
                            return s
            except (subprocess.TimeoutExpired, TimeoutError, hybrid.Deferred) as exc:
                s["reason"] = str(exc)[:400] or "Timed out"
                checkpoint(s, "paused")
                return s
            except BaseException as exc:
                s["reason"] = str(exc)[:400] or "interrupted"
                checkpoint(s, "interrupted")
                raise
