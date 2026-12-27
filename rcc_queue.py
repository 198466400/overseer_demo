"""Overseer RCC persistent development queue."""

import argparse
import json
import sqlite3
import uuid

from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / ".overseer" / "rcc.sqlite"


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def connect():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)

    db = sqlite3.connect(DATABASE, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout = 10000")
    return db


def initialize():
    db = connect()

    try:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'proposed',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS events (
                event_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                details TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(task_id)
                    REFERENCES tasks(task_id)
            );
        """)
        db.commit()
    finally:
        db.close()


def add_task(project, title, description):
    if not all(
        isinstance(value, str) and value.strip()
        for value in (project, title, description)
    ):
        raise ValueError("Task fields required")

    task_id = str(uuid.uuid4())
    created = timestamp()

    db = connect()

    try:
        with db:
            db.execute(
                """
                INSERT INTO tasks
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    project,
                    title,
                    description,
                    "proposed",
                    created,
                    created,
                ),
            )

            db.execute(
                """
                INSERT INTO events
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    task_id,
                    "ARCHITECT",
                    "task_created",
                    json.dumps({"title": title}),
                    created,
                ),
            )
    finally:
        db.close()

    return task_id


def list_tasks():
    db = connect()

    try:
        rows = db.execute(
            "SELECT * FROM tasks ORDER BY created_at DESC"
        ).fetchall()

        return [dict(row) for row in rows]
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser()

    commands = parser.add_subparsers(
        dest="command",
        required=True,
    )

    commands.add_parser("init")
    commands.add_parser("list")

    add = commands.add_parser("add")
    add.add_argument("project")
    add.add_argument("title")
    add.add_argument("description")

    args = parser.parse_args()

    initialize()

    if args.command == "init":
        print("RCC DATABASE READY")

    elif args.command == "add":
        print(
            "TASK CREATED:",
            add_task(
                args.project,
                args.title,
                args.description,
            ),
        )

    elif args.command == "list":
        print(json.dumps(list_tasks(), indent=2))


if __name__ == "__main__":
    main()