"""Read subscription windows using installed CLI control protocols, never model prompts."""

import asyncio
import json
import math
import os
import tempfile
import time
from datetime import datetime

PROVIDERS = ("codex", "claude", "agy")
CLAUDE = [
    "claude",
    "-p",
    "--permission-mode",
    "dontAsk",
    "--permission-prompts",
    "none",
    "--setting-sources",
    "",
    "--strict-mcp-config",
    "--disable-slash-commands",
    "--no-chrome",
    "--no-session-persistence",
    "--tools",
    "",
]


def environment():
    return {
        k: v
        for k, v in os.environ.items()
        if k
        in {
            "HOME",
            "PATH",
            "LANG",
            "LC_ALL",
            "USER",
            "TMPDIR",
            "LOGNAME",
            "SHELL",
            "TERM",
        }
    }


def window(value, reset):
    if isinstance(reset, str):
        reset = datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
    if not (
        type(value) in (int, float)
        and 0 <= value <= 100
        and type(reset) in (int, float)
        and math.isfinite(reset)
        and reset > time.time()
    ):
        raise ValueError("Invalid or expired quota")
    return {"used": round(value, 5), "reset": reset}


def parse(provider, data):
    if provider == "codex":
        pools = data.get("rateLimitsByLimitId") or {"codex": data["rateLimits"]}
        bucket = pools["codex"]
        result = {}
        for key in ("primary", "secondary"):
            w = bucket[key]
            result[{300: "5h", 10080: "weekly"}[w["windowDurationMins"]]] = window(
                w["usedPercent"], w["resetsAt"]
            )
    elif provider == "claude":
        if not data.get("subscription_type") or not data.get("rate_limits_available"):
            raise ValueError("Subscription unavailable")
        result = {}
        for key, name in (
            ("five_hour", "5h"),
            ("seven_day", "weekly"),
            ("seven_day_opus", "opus"),
        ):
            item = data["rate_limits"].get(key)
            if item is None:
                continue
            if item.get("locked_reason"):
                raise ValueError("Claude quota locked")
            used = item.get("utilization_precise")
            if used is None:
                used = item.get("utilization")
            if used is None:
                used = item["used_percentage"]
            result[name] = window(used, item["resets_at"])
    else:
        if data.get("status") != "SUCCESS":
            raise ValueError("Usage unavailable")
        result = {}
        prefix = "3p" if provider == "agy-opus" else "gemini"
        for group in data["command"]["data"]["groups"]:
            for bucket in group["buckets"]:
                name = {prefix + "-weekly": "weekly", prefix + "-5h": "5h"}.get(
                    bucket["id"]
                )
                if name and not bucket.get("disabled"):
                    remaining = bucket["remaining_fraction"]
                    if type(remaining) not in (float, int) or not 0 <= remaining <= 1:
                        raise ValueError("Unknown quota")
                    reset = bucket.get("reset_time")
                    if remaining == 1 and reset in (None, "1970-01-01T00:00:00Z"):
                        result[name] = {"used": 0, "reset": None}
                    else:
                        result[name] = window(100 * (1 - remaining), reset)
    if not {"5h", "weekly"} <= result.keys():
        raise ValueError("Missing quota window")
    return result


async def exchange(proc, provider):
    if provider == "agy":
        stdout, _ = await proc.communicate()
        if proc.returncode:
            raise ValueError("agy usage failed")
        return json.loads(stdout)
    if provider == "codex":
        requests = [
            {
                "id": 1,
                "method": "initialize",
                "params": {"clientInfo": {"name": "local_ai", "version": "1.0.0"}},
            },
            {
                "id": 2,
                "method": "account/rateLimits/read",
                "params": {"excludeResetCreditDetails": True},
            },
        ]
    else:
        requests = [
            {
                "type": "control_request",
                "request_id": "init",
                "request": {"subtype": "initialize"},
            },
            {
                "type": "control_request",
                "request_id": "quota",
                "request": {"subtype": "get_usage", "skip_behaviors": True},
            },
        ]
    for request in requests:
        proc.stdin.write((json.dumps(request) + "\n").encode())
        await proc.stdin.drain()
        while line := await proc.stdout.readline():
            if not line.strip():
                continue
            msg = json.loads(line)
            if provider == "codex":
                if msg.get("id") != request["id"] or "method" in msg:
                    continue
                payload = msg["result"]
                if request["id"] == 1:
                    proc.stdin.write(b'{"method":"initialized"}\n')
            else:
                if (
                    msg.get("type") != "control_response"
                    or msg["response"].get("request_id") != request["request_id"]
                ):
                    continue
                payload = msg["response"]["response"]
            break
        else:
            raise ValueError("No usage response")
    return payload


async def fetch(provider, timeout=15):
    argv = {
        "codex": ["codex", "app-server", "--listen", "stdio://"],
        "claude": [
            *CLAUDE,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
        ],
        "agy": ["agy", "usage", "--json"],
    }[provider]
    with tempfile.TemporaryDirectory() as cwd:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=environment(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=2**20,
        )
        try:
            data = await asyncio.wait_for(exchange(proc, provider), timeout)
            return data
        finally:
            if proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), 2)
                except (ProcessLookupError, TimeoutError):
                    if proc.returncode is None:
                        proc.kill()
                        await proc.wait()


def available(provider, data):
    try:
        if isinstance(data, Exception):
            return {"unavailable": type(data).__name__}
        return parse(provider, data)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return {"unavailable": "missing, expired or unrecognized subscription limits"}


async def snapshots(timeout=15):
    results = await asyncio.gather(
        *(fetch(p, timeout) for p in PROVIDERS), return_exceptions=True
    )
    data = dict(zip(PROVIDERS, results))
    data["agy-opus"] = data["agy"]
    return {p: available(p, r) for p, r in data.items()}


def margin(windows, policy, pool):
    if not {"5h", "weekly"} <= windows.keys():
        return None
    cap = policy.get("limits", {}).get(pool, policy["target_percent"])
    reserve = policy["guard_points"]
    if not 0 <= cap <= 100 or not 0 <= reserve <= 100:
        raise ValueError("Percentage must be between 0 and 100")
    if any(
        w["reset"] is not None and w["reset"] <= time.time() for w in windows.values()
    ):
        return None
    return round(cap - reserve - max(w["used"] for w in windows.values()), 4)


def report(policy):
    return {
        pool: {"windows": data, "dispatch_margin": margin(data, policy, pool)}
        for pool, data in asyncio.run(snapshots()).items()
    }


def validate(policy):
    for value in [
        policy["target_percent"],
        policy["guard_points"],
        *policy.get("limits", {}).values(),
    ]:
        if type(value) not in (int, float) or not 0 <= value <= 100:
            raise ValueError("Invalid hybrid percentage")
    if type(policy["poll_seconds"]) is not int or policy["poll_seconds"] < 0:
        raise ValueError("Expected a nonnegative polling interval")
    if not policy["review"] or not 0 < policy["timeout"] <= 3600:
        raise ValueError("Provide reviewers and a positive timeout up to 3600 seconds")
    if not 0 < policy.get("repair_timeout", 600) <= 3600:
        raise ValueError("Repair timeout must be positive and up to 3600 seconds")
    for name in policy["plan"] + policy["repair"] + policy["review"]:
        route = policy["routes"][name]
        if route["pool"] not in (*PROVIDERS, "agy-opus") or not route["model"]:
            raise ValueError("Unknown subscription or empty model")
