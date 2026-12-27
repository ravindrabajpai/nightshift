"""Token counts, timing summaries, and human-readable run status."""

import json
import re
import time
from functools import lru_cache

SECRET_PATTERN = re.compile(
    r"(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._-]{16,})"
)


def sanitized(value, limit=280):
    if value is None:
        return "Unknown"
    text = str(value)
    if SECRET_PATTERN.search(text):
        return "[redacted]"
    text = re.sub(r"(https?://)[^/\s]+:[^/\s]+@", r"\1[redacted]@", text, flags=re.I)
    return "".join(ch if ch.isprintable() else " " for ch in text)[:limit]


def claude_usage(folder, history):
    fields = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    totals = dict.fromkeys(fields, 0)
    rounds = []
    for entry in history:
        step = entry["step"]
        if not step.endswith("-qa"):
            continue
        tokens = entry.get("tokens") or {}
        if not tokens:
            try:
                response = json.loads((folder / (step + ".log")).read_text())
                if isinstance(response, dict):
                    tokens = response.get("usage") or {}
            except (OSError, ValueError):
                pass
        row = {"step": step, "result": entry.get("result")}
        stderr = folder / (step + ".stderr")
        if (
            not tokens
            and stderr.exists()
            and "Input must be provided either through stdin or as a prompt argument"
            in stderr.read_text(errors="replace")
        ):
            rounds.append(dict(row, result="CLI rejected prompt before inference", total_tokens=0))
            continue
        if (
            not isinstance(tokens, dict)
            or not all(k in tokens for k in fields[:2])
            or any(type(tokens.get(k, 0)) is not int for k in fields)
        ):
            row["total_tokens"] = None
        else:
            row.update({k: tokens.get(k, 0) for k in fields})
            row["total_tokens"] = sum(row[k] for k in fields)
            for k in fields:
                totals[k] += row[k]
        rounds.append(row)
    missing = [r["step"] for r in rounds if r["total_tokens"] is None]
    return {
        "rounds": rounds,
        "usage_pending_or_missing": missing,
        **totals,
        "reported_total_tokens": sum(totals.values()),
        "total_tokens": None if missing else sum(totals.values()),
    }


def worker_log(path):
    """OpenCode step_finish counters split generated text and reasoning."""
    try:
        stat = path.stat()
    except OSError:
        return _worker_counters(path, 0, 0)
    return _worker_counters(path, stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=512)
def _worker_counters(path, modified, size):
    counts = dict(
        input_tokens=0,
        output_tokens=0,
        reasoning_tokens=0,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )
    seen = set()
    steps = 0
    missing = False
    if path.is_file():
        with path.open(errors="replace") as lines:
            for line in lines:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("type") != "step_finish":
                    continue
                part = event.get("part") or {}
                if not isinstance(part, dict):
                    missing = True
                    continue
                identity = part.get("id")
                if identity and identity in seen:
                    continue
                if identity:
                    seen.add(identity)
                t = part.get("tokens")
                if not isinstance(t, dict) or not isinstance(t.get("cache", {}), dict):
                    missing = True
                    continue
                cache = t.get("cache", {})
                values = [
                    t.get("input"),
                    t.get("output"),
                    t.get("reasoning", 0),
                    cache.get("read", 0),
                    cache.get("write", 0),
                ]
                if not all(type(n) is int and n >= 0 for n in values):
                    missing = True
                    continue
                for field, n in zip(counts, values):
                    counts[field] += n
                steps += 1
    total = sum(counts.values())
    return dict(
        counts,
        steps=steps,
        reported_total_tokens=total,
        total_tokens=total if steps and not missing else None,
    )


def worker_usage(folder, history):
    calls = []
    for entry in history:
        step = entry["step"]
        if step.endswith("-implementation"):
            counters = entry.get("worker_usage") or entry.get("qwen") or worker_log(folder / (step + ".log"))
            calls.append(
                dict(
                    counters,
                    step=step,
                    task=entry.get("order"),
                    result=entry.get("result"),
                    seconds=entry.get("seconds"),
                )
            )
    missing = [x["step"] for x in calls if x["total_tokens"] is None]
    totals = (
        {k: sum(c[k] for c in calls) for k in calls[0] if k.endswith("_tokens") and k != "total_tokens"}
        if calls
        else {}
    )
    return dict(
        totals,
        rounds=calls,
        usage_pending_or_missing=missing,
        total_tokens=None if missing else totals.get("reported_total_tokens", 0),
    )


def summary(folder, state):
    history = state["history"]
    times = dict(implementation=0, repair=0, qa=0, checks=0)
    for entry in history:
        phase = entry["step"].split("-")[-1]
        if phase == "implementation" and entry.get("order") == "repair":
            phase = "repair"
        if phase in times:
            elapsed = entry.get("seconds")
            if elapsed is None and entry is history[-1] and state.get("status") == "running":
                elapsed = max(0, time.time() - entry["started"])
            times[phase] += elapsed or 0
    orders = state["plan"].get("orders", [])
    cursor = state.get("cursor", 0)
    return dict(
        run=folder.name,
        status=state["status"],
        reason=state["reason"],
        phase=state["phase"],
        round=state.get("round", 1),
        orders_total=len(orders),
        orders_completed=len(orders) if state["phase"] in ("qa", "checks", "UAT") else cursor,
        planner=state["plan"].get("author"),
        planner_seconds=state["plan"].get("planner_seconds"),
        implementation_model=state["plan"].get("implementation"),
        qa_model=state["plan"].get("qa"),
        active_seconds=round(sum(times.values()), 2),
        **{k + "_seconds": round(v, 2) for k, v in times.items()},
        worker_usage=worker_usage(folder, history),
        claude_usage=claude_usage(folder, history),
    )


def human(stats):
    lines = [
        f"{stats['run']} · {stats['status']} · {stats['phase']} (round {stats['round']}/4)",
        f"Orders: {stats['orders_completed']}/{stats['orders_total']} · "
        f"Active: {stats['active_seconds']}s · Worker: {stats['implementation_model']}",
    ]
    if stats.get("reason"):
        lines.append(f"Note: {sanitized(stats['reason'])}")
    return "\n".join(lines)
