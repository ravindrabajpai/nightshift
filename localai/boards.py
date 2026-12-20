"""Scheduling and Verse HTML transitions. No model controls board state."""

import json
import re
import tomllib
from datetime import datetime
from html import escape, unescape

from . import context
from .projects import ROOT, Board, select

VERSE_GATES = [["just", "gen-ui-docs"], ["just", "check"], ["just", "test"]]
# Browser tests run only when a commit changes code. Board-only commits skip them.
VERSE_E2E = ["just", "e2e"]
# A changed web app is linted before the slower Rust checks.
VERSE_WEB = {
    "apps/web": "apps-web-deps",
    "ether-web": "ether-web-deps",
    "plasma-web": "web-deps",
}


def quick_gates(names):
    """Fast checks for the web apps a step changed. The full gates still follow."""
    return [
        gate
        for app, deps in VERSE_WEB.items()
        if any(n.startswith(app + "/") for n in names)
        for gate in (["just", deps], ["npm", "run", "lint", "--prefix", app])
    ]


def lints(argv):
    return argv == ["just", "check"] or argv[:3] == ["npm", "run", "lint"]
BOARD_FILES = ["docs/build.html", "docs/done.html", "docs/generated-data.js"]


def next_job(jobs):
    done = {t["id"] for t in jobs if t["state"] == "done"}
    active = [t for t in jobs if t["state"] == "doing"]
    if len(active) > 1:
        raise ValueError("Ambiguous task ownership")
    for task in active or jobs:
        if task["state"] in ("todo", "doing") and set(task["deps"]) <= done:
            return task


def generic(queue, objective, files, check):
    rows = (
        queue
        if queue is not None
        else [{"id": "TASK-1", "goal": objective, "files": files}]
    )
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a JSON array of tasks")
    jobs = []
    for row in rows:
        key = row["id"]
        gates = row.get("checks") or ([check] if check else [])
        if not gates or not all(
            isinstance(g, list) and g and all(isinstance(a, str) for a in g)
            for g in gates
        ):
            raise ValueError(
                "Supply --check or a list of check argument arrays for each task"
            )
        if not re.fullmatch("[A-Za-z0-9_-]+", key) or not row["goal"].strip():
            raise ValueError("Invalid task ID or goal")
        for field in ("files", "deps", "steps", "create"):
            entries = row.get(field, [])
            if not isinstance(entries, list) or any(
                not isinstance(e, str) or not e.strip() for e in entries
            ):
                raise ValueError("Expected nonempty strings in " + field)
        jobs.append(
            {
                "id": key,
                "goal": row["goal"],
                "deps": row.get("deps", []),
                "files": row.get("files", []),
                "checks": gates,
                "state": "todo",
                "steps": row.get("steps", []),
                "create": row.get("create", []),
            }
        )
    keys = {t["id"] for t in jobs}
    if len(keys) != len(jobs) or any(set(t["deps"]) - keys for t in jobs):
        raise ValueError("Duplicate task or unknown dependency")
    remaining = {t["id"]: set(t["deps"]) for t in jobs}
    while remaining:
        ready = {k for k, v in remaining.items() if not v}
        if not ready:
            raise ValueError("Dependency cycle")
        remaining = {k: v - ready for k, v in remaining.items() if k not in ready}
    return jobs


def references(repo, key):
    """Bounded, read-only evidence from this task's local Read first links."""
    page = (repo / BOARD_FILES[0]).read_text()
    spec = re.search(
        r'<details class="spec" id="' + re.escape(key) + r'">(.*?)</details>',
        page,
        re.S,
    )
    links = (
        re.search(r"<dt>Read first</dt>\s*<dd>(.*?)</dd>", spec[1], re.S)
        if spec
        else None
    )
    result = {}
    if links:
        for name, anchor in re.findall(
            r'href="([a-zA-Z0-9_-]+\.html)#([a-zA-Z0-9_-]+)"', links[1]
        )[:4]:
            path = "docs/" + name
            if not context.safe(repo, path) or path in BOARD_FILES:
                continue
            body = (repo / path).read_text()
            match = re.search(
                r'<(header|section|h[2-5])[^>]* id="' + re.escape(anchor) + r'"[^>]*>',
                body,
            )
            if match:
                end = (
                    r"</" + match[1] + r">"
                    if match[1] in ("header", "section")
                    else r"<h[2-5]\b|</section>"
                )
                block = re.split(end, body[match.end() :], maxsplit=1)[0]
                text = " ".join(unescape(re.sub(r"<[^>]*>", " ", block)).split())
                if not context.KEY.search(text):
                    result[path + "#" + anchor] = text[:3200]
    return result


def verse(repo, policy=None, retry=None):
    if policy is None:
        policy = tomllib.loads((ROOT / "profiles/verse.toml").read_text())
    board, archive = [Board((repo / p).read_text()).blocks for p in BOARD_FILES[:2]]
    tasks = json.loads(board["tasks"])
    done = {t["id"] for t in json.loads(archive["tasks-done"]) if t["state"] == "done"}
    if retry:
        row = next((r for r in tasks if r["id"] == retry), None)
        if (
            not row
            or row["state"] != "blocked"
            or row["agent"] != "local-ai"
            or any(r["state"] == "doing" for r in tasks)
        ):
            raise ValueError("Expected our own blocked task and no active work")
        row["state"] = "doing"
    key, reason = select(tasks, done, policy, [])
    if retry and key != retry:
        raise ValueError("Blocked task no longer eligible")
    if not key:
        return None, reason
    row = next(t for t in tasks if t["id"] == key)
    if row["state"] == "doing" and row["agent"] != "local-ai":
        return None, "active task belongs to another agent"
    note = " ".join(board["latest"].split())
    if re.search(r"\bDraft\b", board[key], re.IGNORECASE) or re.search(
        r"no task|none until the owner|do not claim|wait for the owner",
        note,
        re.IGNORECASE,
    ):
        return None, "owner decision required"
    if not re.fullmatch("[A-Za-z0-9_-]+", key) or not row["code"]:
        raise ValueError("Expected a scoped Verse task")
    open_steps = re.findall(r"☐\s*\d+[.)]?\s*([^☐☑·]+)", board[key])
    scope = row["code"] + policy.get("extra_files", {}).get(key, [])
    return {
        "id": key,
        "goal": board[key],
        "references": references(repo, key),
        "files": scope,
        "deps": [],
        "state": row["state"],
        "checks": VERSE_GATES,
        "steps": policy.get("steps", {}).get(key, [s.strip() for s in open_steps]),
        "create": policy.get("create", {}).get(key, []),
        "rules": board["section-agent-rules"],
        "handoff": note,
    }, reason


def put_rows(page, name, rows):
    pattern = r'(<script\b[^>]*\bid="' + name + r'"[^>]*>).*?(</script>)'
    body = ",\n".join(
        "    " + json.dumps(r, ensure_ascii=False).replace("</", "<\\/") for r in rows
    )
    return re.sub(
        pattern,
        lambda m: m[1] + "\n  [\n" + body + "\n  ]\n  " + m[2],
        page,
        count=1,
        flags=re.DOTALL,
    )


def insert(page, marker, text):
    if page.count(marker) != 1:
        raise ValueError("Ambiguous board marker " + marker)
    return page.replace(marker, marker + "\n        " + text, 1)


def relink(repo, key):
    """Point other documentation pages at a task that moved to the archive."""
    changed = []
    for path in sorted((repo / "docs").glob("*.html")):
        name = "docs/" + path.name
        if name in BOARD_FILES or path.is_symlink():
            continue
        old = path.read_bytes()
        new = old.replace(
            f'build.html#{key}"'.encode(), f'done.html#{key}"'.encode()
        )
        if new != old:
            path.write_bytes(new)
            changed.append(name)
    return changed


def transition(repo, key, action, detail):
    build, done = [repo / p for p in BOARD_FILES[:2]]
    b, d = build.read_text(), done.read_text()
    rows = json.loads(Board(b).blocks["tasks"])
    row = next(t for t in rows if t["id"] == key)
    if action == "reclaim":
        if row["state"] != "blocked" or row["agent"] != "local-ai":
            raise ValueError("Blocked task ownership changed")
    elif action == "claim":
        if row["state"] != "todo":
            raise ValueError("Expected unclaimed task")
    elif row["state"] != "doing" or row["agent"] != "local-ai":
        raise ValueError("Task ownership changed")
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    row.update(
        state={
            "reclaim": "doing",
            "claim": "doing",
            "step": "doing",
            "blocked": "blocked",
            "done": "done",
        }[action],
        agent="local-ai",
        updated=stamp,
    )
    match = re.search(
        r'<details class="spec" id="' + re.escape(key) + r'">.*?</details>',
        b,
        re.DOTALL,
    )
    if not match:
        raise ValueError("Missing spec " + key)
    spec = match[0]
    message = escape(detail[:600])
    spec, count = re.subn(
        r"(<dt>Notes</dt>\s*<dd>)(.*?)(</dd>)",
        lambda m: m[1] + m[2] + " · " + message + m[3],
        spec,
        count=1,
        flags=re.DOTALL,
    )
    if not count:
        raise ValueError("Missing Notes field")
    if action in ("step", "done"):
        spec = spec.replace("☐", "☑", 1)
        if action == "done" and "☐" in spec:
            raise ValueError("Unchecked Verse steps remain")
    if action == "done":
        rows.remove(row)
        archived = json.loads(Board(d).blocks["tasks-done"])
        d = put_rows(d, "tasks-done", [row] + archived)
        archived_ids = set(re.findall(r'\bid="([^"]+)"', d))
        spec = re.sub(
            r'href="#([^"]+)"',
            lambda x: (
                x[0]
                if x[1] in archived_ids or x[1] == key
                else 'href="build.html#' + x[1] + '"'
            ),
            spec,
        )
        spec = spec.replace(">Open</span>", ">Done</span>")
        d = insert(
            d,
            '<section id="section-done-specs" class="arch-section section-panel" hidden>',
            spec,
        )
        b = b[: match.start()] + b[match.end() :]
        b = b.replace('href="#' + key + '"', 'href="done.html#' + key + '"')
        d = d.replace('href="build.html#' + key + '"', 'href="#' + key + '"')
    else:
        b = b[: match.start()] + spec + b[match.end() :]
    b = put_rows(b, "tasks", rows)
    note = (
        f'<article class="handoff"><h4>{stamp} · local-ai · {key}</h4><ul>'
        f"<li>Did: {message}</li><li>Code state: {action}. Required checks gate this commit.</li>"
        "<li>Uncommitted work: None in the isolated branch after commit.</li>"
        f"<li>Resume at: {key if action in ('step', 'claim', 'reclaim') else 'next approved task'}.</li>"
        "<li>Next step: Recheck dependencies and Owner decisions.</li>"
        "<li>Watch out: Respect outstanding holds.</li></ul></article>"
    )
    b = insert(b, '<div id="handoff-log">', note)
    old = list(re.finditer(r'<article class="handoff">.*?</article>', b, re.DOTALL))[2:]
    ids = set(re.findall(r'\bid="([^"]+)"', d))
    for m in reversed(old):
        b = b[: m.start()] + b[m.end() :]
        moved = re.sub(
            r'href="#([^"]+)"',
            lambda x: x[0] if x[1] in ids else 'href="build.html#' + x[1] + '"',
            m[0],
        )
        d = insert(d, '<div id="handoff-archive">', moved)
    build.write_text(b)
    done.write_text(d)
    return relink(repo, key) if action == "done" else []
