"""Local Splash server profiles, health checks, and model switchover."""

import json
import os
import shutil
import signal
import subprocess
import time
from http.client import HTTPConnection
from urllib.parse import urlsplit

from .git_ops import ROOT, RUNS, write

DEFAULT_ENDPOINT = "http://127.0.0.1:8000/v1"
DEFAULT_NAME = "mistral-nano"
PROFILES = {
    "mistral-nano": ROOT / "profiles" / "opencode-mistral-nano.json",
    "glimmer": ROOT / "profiles" / "opencode-glimmer.json",
    "qwen4-35b": ROOT / "profiles" / "opencode-qwen4-35b.json",
}
DEFAULT_PROFILE = PROFILES[DEFAULT_NAME]
ACTIVE_FILE = RUNS / "active-profile"
SPLASH_NANO_BIN = ROOT.parent / "splash-nano" / "splash"


def active_name():
    if ACTIVE_FILE.is_file():
        name = ACTIVE_FILE.read_text().strip()
        if name in PROFILES:
            return name
    return DEFAULT_NAME


def profile_path(name=None):
    key = name or active_name()
    if key not in PROFILES:
        choices = ", ".join(PROFILES)
        raise ValueError(f"Unknown model profile {key!r}. Choose from: {choices}")
    return PROFILES[key]


def load_config(name=None):
    return json.loads(profile_path(name).read_text())


def model_id(name=None):
    return load_config(name)["model"].split("#")[0].removeprefix("splash/")


def default_config():
    return load_config()


def default_model():
    return model_id()


def set_active(name):
    profile_path(name)
    ACTIVE_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write(ACTIVE_FILE, name + "\n")
    return name


def request(path, payload=None, *, endpoint=DEFAULT_ENDPOINT, timeout=30):
    target = urlsplit(endpoint)
    conn = HTTPConnection(target.hostname, target.port, timeout=timeout)
    try:
        conn.request(
            "POST" if payload is not None else "GET",
            path if path.startswith("/") else "/v1/" + path,
            json.dumps(payload) if payload is not None else None,
            {"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"Splash HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def probe(model=None, *, endpoint=DEFAULT_ENDPOINT):
    """Verify the local Splash endpoint is ready and serving the expected model."""
    started = time.monotonic()
    expected = model_id(model) if model in PROFILES else (model or default_model())
    rows = request("models", endpoint=endpoint).get("data", [])
    ids = [item.get("id") for item in rows]
    if expected not in ids:
        raise ValueError(f"Expected {expected!r} on {endpoint}, found {ids}")
    row = next(item for item in rows if item.get("id") == expected)
    status = request("/status", endpoint=endpoint)
    plan_budget = status.get("memory_plan")
    capacity = (
        plan_budget.get("budget", {}).get("concurrent_requests")
        if isinstance(plan_budget, dict)
        else None
    )
    if capacity is None and isinstance(status.get("frontend"), dict):
        capacity = status["frontend"].get("preparation_capacity")
    return {
        "ready": bool(status.get("ready", True)),
        "endpoint": endpoint,
        "model": expected,
        "context": row.get("max_model_len", row.get("context_length")),
        "capacity": capacity,
        "vision": bool(row.get("vision", False)),
        "reasoning_efforts": row.get("reasoning", {}).get("efforts"),
        "memory_pressure": status.get("memory_pressure"),
        "seconds": round(time.monotonic() - started, 3),
    }


def serve_command(model=None, *, host="127.0.0.1", port=8000):
    """Build the command to launch Splash for the requested model or profile name."""
    raw = model_id(model) if model in PROFILES else (model or default_model())
    name = raw.split("#")[0].removeprefix("splash/")
    # Prefer the PR #1312 build when present (supports Mistral 5 Nano, Glimmer, and Qwen4).
    binary = str(SPLASH_NANO_BIN) if SPLASH_NANO_BIN.exists() else (shutil.which("splash") or "splash")
    return name, [binary, "serve", "--model", name, "--host", host, "--port", str(port)]


def live_instance(*, endpoint=DEFAULT_ENDPOINT):
    """Return currently serving Splash model info, or None if no server is listening."""
    try:
        rows = request("models", endpoint=endpoint, timeout=3).get("data", [])
        status = request("/status", endpoint=endpoint, timeout=3)
    except (OSError, ValueError):
        return None
    inst = status.get("instance") if isinstance(status.get("instance"), dict) else {}
    return {
        "models": [r.get("id") for r in rows],
        "pid": inst.get("pid"),
        "ready": bool(status.get("ready", True)),
    }


def list_profiles(*, endpoint=DEFAULT_ENDPOINT):
    current = active_name()
    live = live_instance(endpoint=endpoint)
    live_models = set(live["models"]) if live else set()
    items = []
    for name, path in PROFILES.items():
        mid = model_id(name)
        items.append({
            "name": name,
            "model": mid,
            "profile": str(path.relative_to(ROOT)),
            "active": name == current,
            "serving": mid in live_models,
        })
    return {"active": current, "endpoint": endpoint, "live": live, "profiles": items}


def _stop_pid(pid, timeout=30):
    if not isinstance(pid, int) or pid <= 1:
        return
    try:
        os.kill(pid, signal.SIGINT)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.5)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass


def switch(name, *, restart=False, port=8000):
    """Switch the active local model profile, optionally restarting Splash on port."""
    set_active(name)
    endpoint = f"http://127.0.0.1:{port}/v1"
    target_model, cmd = serve_command(name, port=port)
    restarted = False
    log_path = None

    if restart:
        live = live_instance(endpoint=endpoint)
        if live and target_model in live["models"]:
            restarted = False
        else:
            if live and live.get("pid"):
                _stop_pid(live["pid"])
            RUNS.mkdir(mode=0o700, parents=True, exist_ok=True)
            log_path = RUNS / f"splash-{port}.log"
            with log_path.open("w") as log:
                proc = subprocess.Popen(
                    cmd, cwd=SPLASH_NANO_BIN.parent if SPLASH_NANO_BIN.exists() else ROOT,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"Splash exited early (code {proc.returncode}). See {log_path}")
                cur = live_instance(endpoint=endpoint)
                if cur and target_model in cur["models"] and cur["ready"]:
                    restarted = True
                    break
                time.sleep(2)
            else:
                raise TimeoutError(f"Timed out waiting for Splash to serve {target_model}. See {log_path}")

    return {
        "active": name,
        "model": target_model,
        "profile": str(profile_path(name).relative_to(ROOT)),
        "restarted": restarted,
        "log": str(log_path) if log_path else None,
        "serve_command": " ".join(cmd),
    }
