"""
OVERSEER | RCC TRIAD
Creator: Dakota Moses

Worker 1: ARCHITECT
Worker 2: SENTINEL
Worker 3: RESOLVER

Development mode: observation and proposals only.
"""

import sys
import time
import json
import platform
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent
EVENTS = ROOT / ".overseer" / "rcc_events.jsonl"

ROLES = {
    "worker-1": "ARCHITECT",
    "worker-2": "SENTINEL",
    "worker-3": "RESOLVER",
}

INTERVAL = 10


def record(role, action, result):
    EVENTS.parent.mkdir(parents=True, exist_ok=True)

    event = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "role": role,
        "action": action,
        "result": result,
    }

    with EVENTS.open("a", encoding="utf-8") as file:
        file.write(json.dumps(event) + "\n")


def architect():
    """Inspect the development framework and identify gaps."""

    targets = [
        "overseer.py",
        "overseer_runtime.py",
        "workers.py",
    ]

    missing = [
        name for name in targets
        if not (ROOT / name).exists()
    ]

    result = {
        "platform": platform.system(),
        "python": platform.python_version(),
        "missing_components": missing,
        "recommendation": (
            "Review missing components"
            if missing
            else "Framework components present"
        ),
    }

    record("ARCHITECT", "framework_inspection", result)
    return result


def sentinel():
    """Inspect recent Overseer events for failures."""

    source = ROOT / ".overseer" / "events.jsonl"

    failures = []

    if source.exists():
        with source.open(encoding="utf-8") as file:
            for line in file:
                try:
                    event = json.loads(line)

                    if event.get("event") in (
                        "worker_exited",
                        "worker_start_failed",
                        "worker_cooldown",
                    ):
                        failures.append(event)

                except json.JSONDecodeError:
                    continue

    result = {
        "failure_count": len(failures),
        "recent_failures": failures[-5:],
    }

    record("SENTINEL", "failure_inspection", result)
    return result


def resolver():
    """Recommend corrections for known failure patterns."""

    source = ROOT / ".overseer" / "events.jsonl"

    recommendations = {
        "SQLITE_LOCK": "Inspect SQLite connection cleanup.",
        "PYTHON_ENCODING": "Check UTF-8 BOM encoding.",
        "MISSING_DEPENDENCY": "Inspect virtual environment dependencies.",
        "AUTH_FAILURE": "Verify authentication configuration.",
        "GIT_IDENTITY": "Inspect repository-local Git identity.",
    }

    detected = set()

    if source.exists():
        with source.open(encoding="utf-8") as file:
            for line in file:
                try:
                    event = json.loads(line)

                    for category in event.get("categories", []):
                        detected.add(category)

                except json.JSONDecodeError:
                    continue

    result = {
        "diagnostics": [
            {
                "category": category,
                "recommendation": recommendations.get(
                    category,
                    "Investigate recorded evidence."
                ),
            }
            for category in sorted(detected)
        ],
        "authorization": "REQUIRED_FOR_MODIFICATIONS",
    }

    record("RESOLVER", "repair_analysis", result)
    return result


def main():
    worker = sys.argv[1] if len(sys.argv) > 1 else ""

    if worker not in ROLES:
        raise SystemExit("Unknown worker identity")

    role = ROLES[worker]

    print(f"[RCC] {role} ONLINE", flush=True)

    while True:
        try:
            if role == "ARCHITECT":
                result = architect()

            elif role == "SENTINEL":
                result = sentinel()

            else:
                result = resolver()

            print(
                f"[RCC] {role}: {json.dumps(result)}",
                flush=True,
            )

            time.sleep(INTERVAL)

        except KeyboardInterrupt:
            break

        except Exception as error:
            record(role, "worker_error", {
                "error": str(error)
            })
            raise


if __name__ == "__main__":
    main()