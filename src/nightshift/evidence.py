"""Streaming OpenCode evidence. Raw transcripts are retained separately."""

import hashlib
import json
import re
import sqlite3
from collections import Counter, deque
from contextlib import closing
from enum import StrEnum
from pathlib import Path


class Fault(StrEnum):
    CONFIRMATION = "routine_confirmation"
    OPTIONAL_DENIED = "optional_denied_tool"
    PERMISSION = "permission_blocker"
    UNSUPPORTED = "unsupported_tool"
    PROVIDER = "model_provider_error"
    TRANSIENT = "transient_runtime_failure"
    TIMEOUT = "timeout"
    MALFORMED = "malformed_event"
    BLOCKER = "implementation_blocker"
    CONTEXT = "context_exhaustion"


OPTIONAL = {"question", "websearch", "web_search", "webfetch", "web_fetch"}
TOKEN_FIELDS = ("input_tokens", "output_tokens", "reasoning_tokens",
                "cache_read_input_tokens", "cache_creation_input_tokens")


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def error_kind(event, tool=None):
    raw = json.dumps(event, ensure_ascii=False).casefold()
    if re.search(r"context.?overflow|context.?length|context.?window|too many tokens", raw):
        return Fault.CONTEXT
    if "timeout" in raw or "timed out" in raw:
        return Fault.TIMEOUT
    if re.search(r"denied|permission|unauthori[sz]ed|forbidden", raw):
        return Fault.OPTIONAL_DENIED if tool in OPTIONAL else Fault.PERMISSION
    if re.search(r"unsupported.?tool|unknown.?tool|tool.?not.?found", raw):
        return Fault.UNSUPPORTED
    if re.search(r"cancel|abort|econnreset|econnrefused|service unavailable|overloaded|rate.?limit|broken pipe", raw):
        return Fault.TRANSIENT
    return Fault.PROVIDER


class OpenCode:
    """Consume only newly appended complete lines while an invocation is alive."""

    def __init__(self, *, session=None, context=None):
        self.session = session
        self.context = context
        self.offset = 0
        self.provider = set()
        self.model = set()
        self.mixed = False
        self.identity_sources = set()
        self.variants = set()
        self.text = ""
        self.errors = []
        self.notes = Counter()
        self.seen = {}
        self.tokens = dict.fromkeys(TOKEN_FIELDS, 0)
        self.steps = 0
        self.missing = False
        self.current = self.peak = self.peak_ordinary = self.estimated_peak = None
        self.last_tool = self.last_stamp = self.activity = None
        self.compactions = None
        self.recent = deque(maxlen=12)
        self.loop = False
        self.tool_ranges = []
        self.check_ranges = []
        self.tool_events = Counter()

    def add(self, line):
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise TypeError
            part = event.get("part") or {}
            if not isinstance(part, dict):
                raise TypeError
        except (TypeError, ValueError, RecursionError):
            self.notes[Fault.MALFORMED] += 1
            return
        kind = event["type"]
        sid = event.get("sessionID") or part.get("sessionID")
        if (kind == "text" and not sid) or (sid is not None and not isinstance(sid, str)):
            self.notes[Fault.MALFORMED] += 1
            return
        if sid:
            if self.session not in (None, sid):
                self.mixed = True
                return
            self.session = sid
        for fields in (event, part):
            for key, target in (("providerID", self.provider), ("modelID", self.model)):
                value = fields.get(key)
                if isinstance(value, str) and value:
                    target.add(value)
                    self.identity_sources.add("stream")
        identity = event.get("id") or part.get("id")
        if isinstance(identity, str):
            key = (kind, identity)
            signature = fingerprint(event)
            if key in self.seen:
                self.notes["duplicate" if self.seen[key] == signature else "conflicting_event"] += 1
                return
            self.seen[key] = signature
        stamp = event.get("timestamp")
        if type(stamp) is int and stamp > 0:
            self.last_stamp = max(self.last_stamp or 0, stamp)
        self.activity = kind if kind in {"text", "tool_use", "step_start", "step_finish", "error"} else "event"
        if kind == "text" and isinstance(part.get("text"), str):
            self.text = part["text"][-100000:]
        elif kind == "error":
            detail = event.get("error")
            tool = event.get("tool") or part.get("tool")
            if tool is None and isinstance(detail, dict):
                tool = detail.get("tool")
            self.errors.append(error_kind(event, tool if isinstance(tool, str) else None))
        elif kind == "step_finish":
            self.account(part.get("tokens"))
        elif kind in ("compaction", "compaction_end") or part.get("type") == "compaction":
            if part.get("status") == "completed" or kind == "compaction_end":
                self.compactions = (self.compactions or 0) + 1
                self.current = None
        elif kind == "tool_use":
            self.tool(part)
        elif kind in ("question", "question_request", "permission_request"):
            tool = part.get("tool") or event.get("permission") or kind
            self.errors.append(Fault.OPTIONAL_DENIED if isinstance(tool, str) and tool in OPTIONAL else Fault.PERMISSION)

    def account(self, tokens):
        if not isinstance(tokens, dict) or not isinstance(tokens.get("cache", {}), dict):
            self.missing = True
            return
        cache = tokens.get("cache", {})
        values = [tokens.get("input"), tokens.get("output"), tokens.get("reasoning", 0),
                  cache.get("read", 0), cache.get("write", 0)]
        if not all(type(n) is int and n >= 0 for n in values):
            self.missing = True
            return
        ordinary, output, reasoning, read, write = values
        if tokens.get("inputIncludesCache") is True:
            ordinary -= read + write
        if tokens.get("outputIncludesReasoning") is True:
            output -= reasoning
        if min(ordinary, output) < 0:
            self.missing = True
            return
        for key, value in zip(TOKEN_FIELDS, (ordinary, output, reasoning, read, write)):
            self.tokens[key] += value
        self.steps += 1
        self.current = ordinary + read + write
        self.peak = max(self.peak or 0, self.current)
        self.peak_ordinary = max(self.peak_ordinary or 0, ordinary)
        self.estimated_peak = max(self.estimated_peak or 0, self.current + output + reasoning)

    def tool(self, part):
        name, state = part.get("tool"), part.get("state")
        if not isinstance(name, str) or not isinstance(state, dict):
            self.notes[Fault.MALFORMED] += 1
            return
        self.last_tool = name if re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", name) else "unknown"
        status = state.get("status")
        status = status if status in ("completed", "error", "running", "pending") else "unknown"
        meta = state.get("metadata")
        exit_code = meta.get("exit", meta.get("exitCode")) if isinstance(meta, dict) else None
        if name in ("shell", "bash") and type(exit_code) is int and exit_code != 0:
            status = "error"
        self.tool_events[f"{self.last_tool}:{status}"] += 1
        params = state.get("input")
        cmd = params.get("command", "") if isinstance(params, dict) else ""
        timing = state.get("time")
        if isinstance(timing, dict):
            start, stop = timing.get("start"), timing.get("end")
            if type(start) is int and type(stop) is int and 0 < start <= stop:
                self.tool_ranges.append((start, stop))
                if name in ("shell", "bash") and isinstance(cmd, str) and re.search(
                    r"\b(test|check|build|compile|pytest|unittest|e2e)\b", cmd
                ):
                    self.check_ranges.append((start, stop))
        if status == "error":
            fault = error_kind(state.get("error", state), name)
            self.notes[fault] += 1
            if fault in (Fault.PERMISSION, Fault.PROVIDER) and name not in OPTIONAL and re.search(
                r"permission|unauthori[sz]ed|forbidden", str(state.get("error", "")), re.IGNORECASE
            ):
                self.errors.append(Fault.PERMISSION)
        if name in ("edit", "write", "patch", "apply_patch") and status == "completed":
            self.recent.clear()
        if (name in ("read", "grep", "glob") and status == "completed") or (
            name in ("bash", "shell") and status == "error"
        ):
            output = str(state.get("error") or state.get("output") or "")
            diagnostics = [line for line in output.splitlines() if re.search(r"\berror\b", line, re.IGNORECASE)]
            diagnostic = re.sub(r"\s+", " ", "\n".join(diagnostics) or output)[:1000]
            self.recent.append(fingerprint([name, params, diagnostic]))
            self.loop = len(self.recent) == self.recent.maxlen and len(set(self.recent)) <= 3

    def read(self, path, *, final=False):
        if not path.is_file():
            return self
        with path.open("rb") as stream:
            stream.seek(self.offset)
            while line := stream.readline(1_000_001):
                if len(line) > 1_000_000:
                    while line and not line.endswith(b"\n"):
                        line = stream.readline(1_000_001)
                    if not line and not final:
                        break
                    self.notes[Fault.MALFORMED] += 1
                elif final or line.endswith(b"\n"):
                    self.add(line)
                else:
                    break
                self.offset = stream.tell()
        return self

    def private_session(self, home, repo, started):
        """Query assistant model metadata from a specific isolated V2 session."""
        database = home / "data/opencode/opencode.db"
        if not self.session or not database.is_file() or not database.resolve().is_relative_to(home):
            return
        try:
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
                row = db.execute("SELECT directory FROM session_v2 WHERE id=?", (self.session,)).fetchone()
                if not row:
                    return
                if not isinstance(row[0], str) or Path(row[0]).resolve() != repo.resolve():
                    self.mixed = True
                    return
                cutoff = int((started or 0) * 1000)
                for provider, model, variant in db.execute(
                    "SELECT DISTINCT json_extract(data,'$.model.providerID'), "
                    "json_extract(data,'$.model.id'), json_extract(data,'$.model.variant') "
                    "FROM session_message WHERE session_id=? AND type='assistant' AND time_created>=?",
                    (self.session, cutoff),
                ):
                    for value, target in ((provider, self.provider), (model, self.model), (variant, self.variants)):
                        if isinstance(value, str) and value:
                            target.add(value)
                            self.identity_sources.add("private_session")
                compactions = db.execute(
                    "SELECT COUNT(*) FROM session_message WHERE session_id=? AND type='compaction' "
                    "AND time_created>=? AND json_extract(data,'$.status')='completed'",
                    (self.session, cutoff),
                ).fetchone()[0]
                self.compactions = max(self.compactions or 0, compactions)
        except (sqlite3.Error, OSError):
            self.notes["private_session_unavailable"] += 1

    def usage(self):
        total = sum(self.tokens.values())
        return dict(self.tokens, steps=self.steps, reported_total_tokens=total,
                    total_tokens=total if self.steps and not self.missing else None)

    def snapshot(self):
        def occupied(intervals):
            end = elapsed = 0
            for start, stop in sorted(intervals):
                elapsed += max(0, stop - max(start, end))
                end = max(end, stop)
            return elapsed / 1000
        return {
            "version": 1, "session": self.session,
            "provider": next(iter(self.provider)) if len(self.provider) == 1 else None,
            "model": next(iter(self.model)) if len(self.model) == 1 else None,
            "identity_conflict": self.mixed or len(self.provider) > 1 or len(self.model) > 1,
            "identity_sources": sorted(self.identity_sources), "reasoning_variants": sorted(self.variants),
            "event_counts": dict(self.notes), "errors": list(dict.fromkeys(self.errors)),
            "last_activity": self.last_stamp / 1000 if self.last_stamp else None,
            "activity": self.activity, "last_tool": self.last_tool,
            "current_context": self.current, "peak_context": self.peak, "peak_ordinary": self.peak_ordinary,
            "estimated_peak": self.estimated_peak, "compactions": self.compactions,
            "context_warning": self.peak >= self.context["context"] * self.context["warning"]
            if self.peak is not None and self.context else None,
            "repeated_loop": self.loop, "usage": self.usage(),
            "tool_outcomes": dict(self.tool_events),
            "tool_seconds": occupied(self.tool_ranges) if self.tool_ranges else None,
            "tool_verification_seconds": occupied(self.check_ranges) if self.check_ranges else None,
        }


def sum_usage(summaries):
    usages = [row["usage"] for row in summaries]
    fields = (*TOKEN_FIELDS, "steps", "reported_total_tokens")
    total = {field: sum(u[field] for u in usages) for field in fields}
    total["total_tokens"] = total["reported_total_tokens"] if usages and all(
        u["total_tokens"] is not None for u in usages
    ) else None
    return total
