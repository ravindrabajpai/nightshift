"""Foreground server supervisor. Only signal a process started by this invocation."""

import argparse
import fcntl
import json
import os
import socket
import subprocess
import time
import tomllib
from pathlib import Path

from . import runner, workers
from .projects import ROOT


def sample():
    try:
        return subprocess.check_output(
            ["sysctl", "-n", "vm.swapusage"], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return "swap unavailable"


def activity(s):
    for event in reversed(s.get("checks", [])):
        if event["result"] == "running":
            return f'{event["action"]} {" ".join(event["argv"][:2])} attempt {event["attempt"]}'
    frontier = s.get("frontier", [])
    if frontier and frontier[-1]["result"] == "started":
        return f'{frontier[-1]["role"]} via {frontier[-1]["route"]}'
    return s.get("reason", "")[:160]


def watch(key):
    while True:
        s = runner.load(key)
        print(
            s["status"],
            s["head"][:8],
            len(s["history"]),
            "commits",
            len(s["attempts"]),
            "worker calls",
            len(s.get("frontier", [])),
            "subscription requests",
            activity(s),
            sample(),
            flush=True,
        )
        if s["status"] in ("paused", "blocked", "finished", "interrupted"):
            return 0
        time.sleep(3)


def register(sub):
    p = sub.add_parser("server", help="Probe or supervise a dedicated local endpoint")
    p.add_argument("mode", choices=["probe", "serve", "switch", "stop"])
    p.add_argument("--model")
    p.add_argument("--settings", type=Path, default=ROOT / "settings.toml")
    p.add_argument("--endpoint")
    p.add_argument(
        "--then", nargs=argparse.REMAINDER, help="Run a client command while serving"
    )


def probe(cfg):
    start = time.monotonic()
    workers.ask("Reply OK.", dict(cfg, worker="direct", tokens=64, timeout=30))
    print(
        json.dumps(
            {
                "ready": True,
                "seconds": round(time.monotonic() - start, 2),
                "swap": sample(),
            }
        ),
        flush=True,
    )


def server(a):
    cfg = tomllib.loads(a.settings.read_text())
    if a.endpoint:
        cfg["endpoint"] = a.endpoint
    addr = workers.address(cfg["endpoint"])
    if a.model:
        cfg["model"] = cfg.get("models", {}).get(a.model, a.model)
    if a.mode == "probe":
        probe(cfg)
        return 0
    control = runner.RUNS / f"control-{addr.port}"
    runner.RUNS.mkdir(mode=0o700, exist_ok=True)
    if a.mode in ("switch", "stop"):
        if a.mode == "switch" and not a.model:
            raise ValueError("Choose --model")
        with control.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if control.exists():
                    raise ValueError("Previous request still pending")
                tmp = control.with_suffix(".request")
                tmp.write_text(json.dumps({"mode": a.mode, "model": cfg["model"]}))
                tmp.replace(control)
                print("Requested", a.mode, "on managed server", addr.port)
                return 0
            raise ValueError("No managed server on this port")
    with control.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        control.unlink(missing_ok=True)
        while True:
            result = serve_one(cfg, addr, control, a.then)
            if isinstance(result, int):
                return result
            cfg["model"] = result


def serve_one(cfg, addr, control, then):
    if cfg["model"] == "default_model" or not addr.port:
        raise ValueError("Select a model and an explicit port")
    with socket.socket() as sock:
        sock.bind((addr.hostname, addr.port))
    argv = [
        arg.format(model=cfg["model"], port=addr.port)
        for arg in cfg["server"]["command"]
    ]
    process = subprocess.Popen(
        argv, start_new_session=True, env=dict(os.environ, HF_HUB_OFFLINE="1")
    )
    try:
        for _ in range(120):
            if process.poll() is not None:
                raise ValueError("Server exited during startup")
            try:
                probe(cfg)
                break
            except ConnectionRefusedError:
                time.sleep(1)
        else:
            raise TimeoutError("Server unavailable")
        if then:
            return subprocess.call(then)
        while process.poll() is None:
            if control.exists():
                request = json.loads(control.read_text())
                control.unlink()
                if request["mode"] == "stop":
                    return 0
                return request["model"]
            time.sleep(0.5)
        return process.returncode
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
