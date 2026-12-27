"""Run-owned subprocess execution, process-group cleanup, and file-lease locks."""

import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from .git_ops import git, write

PRIVATE_READ_DENY = ("~/.ssh", "~/.aws", "~/.gnupg", "~/.config/gh")


def held(path):
    """Return True if another process currently holds the exclusive lock on path."""
    if not path.is_file():
        return False
    with path.open("rb") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def journal(path, state):
    write(path, json.dumps(state))


def end_group(proc):
    """Terminate an entire process group gracefully, then force-kill if needed."""
    for sig, wait in ((signal.SIGTERM, 20), (signal.SIGKILL, 10)):
        try:
            os.killpg(proc.pid, sig)
            proc.wait(wait)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            continue
    proc.poll()


def claude_qa_argv(model, effort="high"):
    """Build a read/test-only Claude CLI command for independent QA."""
    sandbox = {
        "enabled": True,
        "autoAllowBashIfSandboxed": True,
        "allowUnsandboxedCommands": False,
        "filesystem": {"denyWrite": ["./.git"], "denyRead": list(PRIVATE_READ_DENY)},
        "network": {
            "allowLocalBinding": True,
            "allowedDomains": ["localhost", "127.0.0.1"],
        },
    }
    return [
        "claude", "-p", "--model", model, "--effort", effort,
        "--permission-mode", "acceptEdits", "--permission-prompts", "none",
        "--setting-sources", "project", "--strict-mcp-config", "--no-chrome",
        "--no-session-persistence", "--output-format", "json",
        "--tools", "Bash,Read,Edit,Write,Grep,Glob",
        "--disallowedTools", "Bash(git commit *)", "Bash(git push *)",
        "--settings", json.dumps({"sandbox": sandbox}),
        "--",
    ]


def execute_leased(command, log, timeout, *, cwd, stdin=subprocess.DEVNULL):
    """Run a command inside a lease-locked child launcher so interrupted runs are detectable."""
    process_path = log.with_suffix(".process.json")
    lease_path = log.with_suffix(".lease")
    with lease_path.open("xb") as handle, log.open("xb") as out, log.with_suffix(".stderr").open("xb") as err:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), str(handle.fileno()),
             str(process_path), str(timeout), *command],
            cwd=cwd, stdin=stdin, pass_fds=(handle.fileno(),),
            stdout=out, stderr=err, start_new_session=True,
        )
        try:
            proc.wait()
        finally:
            if proc.poll() is None:
                end_group(proc)
        result = json.loads(process_path.read_text()) if process_path.exists() else {}
        result["launcher_exit"] = proc.returncode
        journal(log.with_suffix(".outcome.json"), result)
        if proc.returncode != 0 or result.get("status") != "exited":
            raise RuntimeError(f"Command failed, inspect {log.name}")
        return result


def invoke(command, work, timeout, output):
    """Run OpenCode (via leased stdin prompt) or a general command with progress heartbeats."""
    if command[:2] == ["opencode", "run"]:
        prompt = output.with_suffix(".prompt")
        write(prompt, command[-1])
        with prompt.open("rb") as stream:
            return execute_leased(command[:-1], output, timeout, cwd=work, stdin=stream)
    print(f"Working in {work}\nOutput {output}\nErrors {output.with_suffix('.stderr')}", flush=True)
    with output.open("wb") as stream, output.with_suffix(".stderr").open("wb") as errors:
        proc = subprocess.Popen(
            command, cwd=work, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=stream, stderr=errors,
        )
        try:
            started = time.monotonic()
            while True:
                elapsed = time.monotonic() - started
                if elapsed >= timeout:
                    raise RuntimeError(f"{command[0]} timed out after {timeout}s")
                try:
                    code = proc.wait(min(15, timeout - elapsed))
                    break
                except subprocess.TimeoutExpired:
                    print(
                        f"  {command[0]} · {time.monotonic() - started:.0f}s elapsed · "
                        f"{output.stat().st_size:,} bytes logged · "
                        f"HEAD {git(work, 'rev-parse', '--short', 'HEAD')}",
                        flush=True,
                    )
            if code:
                raise RuntimeError(f"{command[0]} failed. Inspect {output.name}")
            return {"exit_code": code, "signal": None}
        except BaseException:
            if proc.poll() is None:
                end_group(proc)
            raise


def _launch_child():
    """Internal entrypoint invoked by execute_leased to hold the lease through child exit."""
    fd, filename, timeout, *command = sys.argv[1:]
    lease_fd = int(fd)
    os.fstat(lease_fd)
    path = Path(filename)
    state = {
        "version": 1, "launcher_pid": os.getpid(), "group": os.getpgrp(),
        "started": time.time(), "status": "launching",
    }
    journal(path, state)
    deadline = time.monotonic() + float(timeout)
    try:
        child = subprocess.Popen(command, pass_fds=(lease_fd,))
        state.update(status="running", pid=child.pid)
        journal(path, state)
        code = child.wait(max(0.01, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        state.update(status="timeout", ended=time.time(), exit_code=None, signal=None)
        journal(path, state)
        os.killpg(os.getpgrp(), signal.SIGKILL)
        raise
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        state.update(status="launch_failed", ended=time.time(), exit_code=None, error=type(exc).__name__)
        journal(path, state)
        return 125
    state.update(
        status="exited", ended=time.time(),
        exit_code=code if code >= 0 else None,
        signal=-code if code < 0 else None,
    )
    journal(path, state)
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(_launch_child())
