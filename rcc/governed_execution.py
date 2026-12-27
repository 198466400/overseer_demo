"""RCC governed task execution v0.3.

Development workflow gate.

This module does not establish a security boundary
against workers with direct database write access.
"""

import argparse
import hashlib
import json
import sqlite3
import sys
import time
import uuid

from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / ".overseer" / "governed_tasks.sqlite"

STATES = {
    "proposed",
    "approved",
    "claimed",
    "done",
    "failed",
    "unknown",
}


def now():
    return datetime.now(timezone.utc)


def stamp(value=None):
    return (value or now()).isoformat()


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def digest(value):
    return hashlib.sha256(
        canonical(value).encode("utf-8")
    ).hexdigest()


def task_spec(row):
    return {
        "project_id": row["project_id"],
        "operation": row["operation"],
        "target": row["target"],
        "parameters": json.loads(row["parameters"]),
    }


class GovernedTasks:

    def __init__(self, database=DEFAULT_DB):
        self.database = Path(database)
        self.database.parent.mkdir(
            parents=True,
            exist_ok=True,
        )
        self.initialize()

    def connect(self):
        db = sqlite3.connect(
            self.database,
            timeout=10,
        )
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 10000")
        return db

    def initialize(self):
        db = self.connect()

        try:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    target TEXT NOT NULL,
                    parameters TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'proposed',
                    approved_hash TEXT,
                    approved_by TEXT,
                    approved_until TEXT,
                    claimed_by TEXT,
                    claimed_at TEXT,
                    result TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
            """)
            db.commit()
        finally:
            db.close()

    def event(self, db, task_id, action, actor, details):
        db.execute(
            """
            INSERT INTO events
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                task_id,
                action,
                actor,
                canonical(details),
                stamp(),
            ),
        )

    def create(self, project_id, target):
        if not project_id or not target:
            raise ValueError("Project and target required")

        task_id = str(uuid.uuid4())

        db = self.connect()

        try:
            with db:
                db.execute(
                    """
                    INSERT INTO tasks(
                        task_id,
                        project_id,
                        operation,
                        target,
                        parameters,
                        state,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        project_id,
                        "inspect_file",
                        target,
                        "{}",
                        "proposed",
                        stamp(),
                    ),
                )

                self.event(
                    db,
                    task_id,
                    "task_created",
                    "OVERSEER",
                    {"target": target},
                )
        finally:
            db.close()

        return task_id

    def get(self, task_id):
        db = self.connect()

        try:
            row = db.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()

            return dict(row) if row else None
        finally:
            db.close()

    def approve(self, task_id, actor, ttl=300):
        if not actor:
            raise ValueError("Approver required")

        db = self.connect()

        try:
            with db:
                row = db.execute(
                    "SELECT * FROM tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()

                if row is None or row["state"] != "proposed":
                    raise PermissionError(
                        "Only proposed tasks may be approved"
                    )

                approved_hash = digest(task_spec(row))

                db.execute(
                    """
                    UPDATE tasks
                    SET state='approved',
                        approved_hash=?,
                        approved_by=?,
                        approved_until=?
                    WHERE task_id=? AND state='proposed'
                    """,
                    (
                        approved_hash,
                        actor,
                        stamp(
                            now() + timedelta(seconds=ttl)
                        ),
                        task_id,
                    ),
                )

                self.event(
                    db,
                    task_id,
                    "approved",
                    actor,
                    {"hash": approved_hash},
                )
        finally:
            db.close()

    def claim(self, task_id, worker):
        if not worker:
            raise ValueError("Worker required")

        db = self.connect()

        try:
            db.execute("BEGIN IMMEDIATE")

            row = db.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()

            if row is None:
                raise ValueError("Unknown task")

            actual_hash = digest(task_spec(row))

            valid = (
                row["state"] == "approved"
                and row["approved_hash"] == actual_hash
                and row["approved_until"] > stamp()
            )

            if not valid:
                if (
                    row["state"] == "approved"
                    and row["approved_hash"] != actual_hash
                ):
                    db.execute(
                        """
                        UPDATE tasks
                        SET state='proposed',
                            approved_hash=NULL,
                            approved_by=NULL,
                            approved_until=NULL
                        WHERE task_id=?
                        """,
                        (task_id,),
                    )

                    self.event(
                        db,
                        task_id,
                        "approval_invalidated",
                        "OVERSEER",
                        {},
                    )

                    db.commit()

                raise PermissionError(
                    "Task approval missing, expired, or changed"
                )

            cursor = db.execute(
                """
                UPDATE tasks
                SET state='claimed',
                    claimed_by=?,
                    claimed_at=?
                WHERE task_id=?
                  AND state='approved'
                  AND approved_hash=?
                """,
                (
                    worker,
                    stamp(),
                    task_id,
                    actual_hash,
                ),
            )

            if cursor.rowcount != 1:
                raise PermissionError(
                    "Task already claimed"
                )

            self.event(
                db,
                task_id,
                "claimed",
                worker,
                {"hash": actual_hash},
            )

            db.commit()

            return task_spec(row)

        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise

        finally:
            db.close()

    def finish(self, task_id, worker, success, result):
        db = self.connect()

        try:
            with db:
                cursor = db.execute(
                    """
                    UPDATE tasks
                    SET state=?, result=?
                    WHERE task_id=?
                      AND state='claimed'
                      AND claimed_by=?
                    """,
                    (
                        "done" if success else "failed",
                        canonical(result),
                        task_id,
                        worker,
                    ),
                )

                if cursor.rowcount != 1:
                    raise PermissionError(
                        "Invalid completion"
                    )

                self.event(
                    db,
                    task_id,
                    "done" if success else "failed",
                    worker,
                    result,
                )
        finally:
            db.close()

    def expire_claims(self, timeout=30):
        cutoff = stamp(
            now() - timedelta(seconds=timeout)
        )

        db = self.connect()

        try:
            with db:
                rows = db.execute(
                    """
                    SELECT task_id
                    FROM tasks
                    WHERE state='claimed'
                      AND claimed_at < ?
                    """,
                    (cutoff,),
                ).fetchall()

                for row in rows:
                    db.execute(
                        """
                        UPDATE tasks
                        SET state='unknown'
                        WHERE task_id=?
                          AND state='claimed'
                        """,
                        (row["task_id"],),
                    )

                    self.event(
                        db,
                        row["task_id"],
                        "unknown",
                        "OVERSEER",
                        {"reason": "claim timeout"},
                    )

                return len(rows)
        finally:
            db.close()


def inspect_file(workspace, target):
    root = Path(workspace).resolve()
    path = (root / target).resolve()

    if not path.is_relative_to(root):
        raise PermissionError("Target outside workspace")

    if not path.is_file():
        raise FileNotFoundError(target)

    return {
        "target": target,
        "size": path.stat().st_size,
        "sha256": hashlib.sha256(
            path.read_bytes()
        ).hexdigest(),
    }


def execute_task(store, task_id, workspace, worker="RCC"):
    specification = store.claim(task_id, worker)

    try:
        if specification["operation"] != "inspect_file":
            raise PermissionError("Operation unavailable")

        result = inspect_file(
            workspace,
            specification["target"],
        )

        store.finish(
            task_id,
            worker,
            True,
            result,
        )

        return result

    except Exception as exc:
        store.finish(
            task_id,
            worker,
            False,
            {
                "error": type(exc).__name__,
                "message": str(exc),
            },
        )
        raise


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--database",
        default=str(DEFAULT_DB),
    )

    commands = parser.add_subparsers(
        dest="command",
        required=True,
    )

    create = commands.add_parser("create")
    create.add_argument("project")
    create.add_argument("target")

    approve = commands.add_parser("approve")
    approve.add_argument("task_id")
    approve.add_argument("actor")

    run = commands.add_parser("run")
    run.add_argument("task_id")
    run.add_argument("workspace")

    show = commands.add_parser("show")
    show.add_argument("task_id")

    commands.add_parser("expire")

    args = parser.parse_args()

    store = GovernedTasks(args.database)

    if args.command == "create":
        print(store.create(args.project, args.target))

    elif args.command == "approve":
        store.approve(args.task_id, args.actor)
        print("APPROVED")

    elif args.command == "run":
        print(
            json.dumps(
                execute_task(
                    store,
                    args.task_id,
                    args.workspace,
                ),
                indent=2,
            )
        )

    elif args.command == "show":
        print(
            json.dumps(
                store.get(args.task_id),
                indent=2,
            )
        )

    elif args.command == "expire":
        print(
            "UNKNOWN CLAIMS:",
            store.expire_claims(),
        )


if __name__ == "__main__":
    main()