"""Worker contract: a prompt in, one final answer out."""

import hashlib
import http.client
import json
import os
import signal
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


def command(argv, cwd, timeout, payload="", env=None, separate=False, log=None):
    with (
        log.open("x+b") if log else tempfile.TemporaryFile() as out,
        subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=subprocess.DEVNULL if separate else subprocess.STDOUT,
            start_new_session=True,
        ) as proc,
    ):
        try:
            proc.communicate(payload.encode(), timeout=timeout)
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
        out.seek(max(0, out.tell() - 100000))
        return proc.returncode, out.read().decode(errors="replace")


def address(url):
    u = urlsplit(url)
    if (
        u.scheme != "http"
        or u.hostname != "127.0.0.1"
        or u.username
        or u.query
        or u.fragment
    ):
        raise ValueError("Use a loopback URL such as http://127.0.0.1:8080/v1")
    return u


def direct(prompt, cfg):
    u = address(cfg["endpoint"])
    client = http.client.HTTPConnection(u.hostname, u.port, timeout=cfg["timeout"])
    body = {
        "model": cfg["model"],
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": cfg["tokens"],
    }
    try:
        client.request(
            "POST",
            u.path.rstrip("/") + "/chat/completions",
            json.dumps(body),
            {"Content-Type": "application/json"},
        )
        response = client.getresponse()
        if response.status != 200:
            raise ValueError(f"Inference HTTP {response.status}")
        choice = json.loads(response.read(2_000_000))["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError("Incomplete completion: " + str(choice["finish_reason"]))
        return choice["message"]["content"]
    finally:
        client.close()


def external(prompt, cfg):
    with tempfile.TemporaryDirectory() as folder:
        env = {k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR") if k in os.environ}
        env.update(
            HOME=folder, LOCAL_AI_ENDPOINT=cfg["endpoint"], LOCAL_AI_MODEL=cfg["model"]
        )
        if cfg["worker"] == "hermes":
            # Hermes starts an idle-exit gateway that outlives the CLI process.
            key = hashlib.sha256(
                json.dumps([cfg["endpoint"], cfg["model"]]).encode()
            ).hexdigest()[:12]
            home = Path(__file__).resolve().parents[1] / ".runs" / ("hermes-" + key)
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
            env.update(
                HOME=str(home),
                HERMES_HOME=str(home),
                OPENAI_API_KEY="local",
                HF_HUB_OFFLINE="1",
            )
            argv = [
                "hermes",
                "chat",
                "--safe-mode",
                "--toolsets",
                "todo",
                "-Q",
                "--oneshot",
                "--query-file",
                "-",
                "--provider",
                "custom",
                "--base-url",
                cfg["endpoint"],
                "--model",
                cfg["model"],
                "--max-turns",
                "1",
            ]
        else:
            argv = cfg["command"]
            if not isinstance(argv, list) or not argv:
                raise ValueError('Expected command = ["executable", ...] in settings')
        code, output = command(argv, folder, cfg["timeout"], prompt, env, separate=True)
        if code:
            raise ValueError(f"Worker exited {code}: {output[-500:]}")
        return output.strip()


def ask(prompt, cfg):
    address(cfg["endpoint"])
    worker = {"direct": direct, "hermes": external, "command": external}[cfg["worker"]]
    answer = worker(prompt, cfg)
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Empty worker answer")
    return answer
