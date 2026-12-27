"""OVERSEER: Continuous Development Supervisor.

Supervises three existing workers.
Captures failures.
Applies bounded restart policies.
Records diagnostic evidence.
Preserves original source files.
"""

import argparse
import hashlib
import json
import re
import signal
import subprocess
import sys
import time

from collections import deque
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent
WORKERS = ("worker-1", "worker-2", "worker-3")

CHECK_INTERVAL = 3
MAX_RESTARTS = 5
RESTART_WINDOW = 120
COOLDOWN = 60
HEALTHY_RESET = 120

LOG_DIR = ROOT / ".overseer" / "logs"
EVENT_FILE = ROOT / ".overseer" / "events.jsonl"

RULES = {
    "SQLITE_LOCK": (
        "WinError 32",
        "database is locked",
    ),
    "PYTHON_ENCODING": (
        "U+FEFF",
        "invalid non-printable character",
    ),
    "MISSING_DEPENDENCY": (
        "ModuleNotFoundError",
        "No module named",
    ),
    "AUTH_FAILURE": (
        "401 Unauthorized",
        "AUTH_REQUIRED",
    ),
    "GIT_IDENTITY": (
        "unable to auto-detect email address",
    ),
    "POWERSHELL_SYNTAX": (
        "Missing expression after unary operator",
        "Unexpected token",
    ),
}


def now():
    return datetime.now(timezone.utc).isoformat()


def redact(text):
    text = re.sub(
        r"(?i)(Bearer\s+)[^\s]+",
        r"\1[REDACTED]",
        text,
    )

    text = re.sub(
        r"(?i)((?:token|password|secret|api_key)"
        r"\s*[:=]\s*)[^\s,;]+",
        r"\1[REDACTED]",
        text,
    )

    return text


def classify(text):
    lowered = text.lower()
    return [
        name
        for name, patterns in RULES.items()
        if any(p.lower() in lowered for p in patterns)
    ]


def record(event):
    EVENT_FILE.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    event["timestamp"] = now()

    payload = json.dumps(
        event,
        sort_keys=True,
        default=str,
    )

    event["sha256"] = hashlib.sha256(
        payload.encode("utf-8")
    ).hexdigest()

    with EVENT_FILE.open(
        "a",
        encoding="utf-8",
    ) as handle:
        handle.write(
            json.dumps(event, sort_keys=True) + "\n"
        )


class WorkerState:

    def __init__(self, name):
        self.name = name
        self.process = None
        self.log_handle = None
        self.log_path = None
        self.started = 0.0
        self.restart_times = deque()
        self.cooldown_until = 0.0
        self.generation = 0


class OverseerRuntime:

    def __init__(self):
        self.states = {
            name: WorkerState(name)
            for name in WORKERS
        }

        self.running = True

        LOG_DIR.mkdir(
            parents=True,
            exist_ok=True,
        )

    def start_worker(self, state):
        state.generation += 1

        state.log_path = (
            LOG_DIR
            / f"{state.name}-{state.generation}.log"
        )

        state.log_handle = state.log_path.open(
            "ab",
        )

        command = [
            sys.executable,
            "-u",
            str(ROOT / "workers.py"),
            state.name,
        ]

        try:
            state.process = subprocess.Popen(
                command,
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=state.log_handle,
                stderr=subprocess.STDOUT,
                shell=False,
            )
        except Exception:
            state.log_handle.close()
            state.log_handle = None
            state.process = None
            raise

        state.started = time.monotonic()

        record({
            "event": "worker_started",
            "worker": state.name,
            "pid": state.process.pid,
            "generation": state.generation,
        })

        print(
            f"[OVERSEER] STARTED {state.name} "
            f"pid={state.process.pid}",
            flush=True,
        )

    def inspect_failure(self, state, exit_code):
        if state.log_handle:
            state.log_handle.close()
            state.log_handle = None

        text = ""

        if state.log_path.exists():
            with state.log_path.open(
                "rb",
            ) as handle:
                handle.seek(
                    max(0, state.log_path.stat().st_size - 16384)
                )
                text = handle.read().decode(
                    "utf-8",
                    errors="replace",
                )

        categories = classify(text)

        record({
            "event": "worker_exited",
            "worker": state.name,
            "exit_code": exit_code,
            "categories": categories,
            "log": str(state.log_path),
            "excerpt": redact(text[-2000:]),
        })

        print(
            f"[OVERSEER] EXIT {state.name} "
            f"code={exit_code} "
            f"diagnostics={categories}",
            flush=True,
        )

    def supervise(self, state):
        current = time.monotonic()

        if state.process is not None:
            exit_code = state.process.poll()

            if exit_code is None:
                if (
                    current - state.started >= HEALTHY_RESET
                    and state.restart_times
                ):
                    state.restart_times.clear()

                return

            self.inspect_failure(state, exit_code)
            state.process = None

        if current < state.cooldown_until:
            return

        while (
            state.restart_times
            and current - state.restart_times[0]
            > RESTART_WINDOW
        ):
            state.restart_times.popleft()

        if len(state.restart_times) >= MAX_RESTARTS:
            state.cooldown_until = current + COOLDOWN
            state.restart_times.clear()

            record({
                "event": "worker_cooldown",
                "worker": state.name,
                "seconds": COOLDOWN,
            })

            print(
                f"[OVERSEER] COOLDOWN {state.name} "
                f"for {COOLDOWN}s",
                flush=True,
            )

            return

        state.restart_times.append(current)

        try:
            self.start_worker(state)
        except Exception as exc:
            record({
                "event": "worker_start_failed",
                "worker": state.name,
                "error": redact(str(exc)),
            })

            print(
                f"[OVERSEER] START FAILED "
                f"{state.name}: {type(exc).__name__}",
                flush=True,
            )

    def shutdown(self):
        self.running = False

        print(
            "[OVERSEER] SHUTTING DOWN",
            flush=True,
        )

        for state in self.states.values():
            process = state.process

            if process and process.poll() is None:
                process.terminate()

        for state in self.states.values():
            process = state.process

            if process:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

            if state.log_handle:
                state.log_handle.close()
                state.log_handle = None

        record({
            "event": "supervisor_stopped",
        })

    def run(self):
        record({
            "event": "supervisor_started",
            "workers": list(WORKERS),
        })

        print(
            "[OVERSEER] CONTINUOUS SUPERVISION ACTIVE",
            flush=True,
        )

        try:
            while self.running:
                for state in self.states.values():
                    self.supervise(state)

                time.sleep(CHECK_INTERVAL)

        except KeyboardInterrupt:
            pass

        finally:
            self.shutdown()


def self_test():
    assert classify("PermissionError: [WinError 32]") == [
        "SQLITE_LOCK"
    ]

    assert "PYTHON_ENCODING" in classify(
        "SyntaxError: invalid non-printable character U+FEFF"
    )

    assert "MISSING_DEPENDENCY" in classify(
        "ModuleNotFoundError: No module named pytest"
    )

    assert "abc123" not in redact(
        "Bearer abc123"
    )

    assert len(WORKERS) == 3

    print(
        "OVERSEER SELF-TEST PASSED",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--self-test",
        action="store_true",
    )

    args = parser.parse_args()

    if args.self_test:
        self_test()
        return

    OverseerRuntime().run()


if __name__ == "__main__":
    main()