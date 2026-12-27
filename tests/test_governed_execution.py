import sqlite3
import tempfile
import unittest

from pathlib import Path

from rcc.governed_execution import (
    GovernedTasks,
    execute_task,
)


class GovernedExecutionTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

        self.store = GovernedTasks(
            self.root / "tasks.sqlite"
        )

        (self.root / "sample.txt").write_text(
            "OVERSEER RCC TEST",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def task(self):
        return self.store.create(
            "OVERSEER",
            "sample.txt",
        )

    def test_unapproved_denied(self):
        task = self.task()

        with self.assertRaises(PermissionError):
            execute_task(
                self.store,
                task,
                self.root,
            )

    def test_approved_execution(self):
        task = self.task()

        self.store.approve(task, "Dakota")

        result = execute_task(
            self.store,
            task,
            self.root,
        )

        self.assertEqual(
            result["size"],
            len("OVERSEER RCC TEST"),
        )

        self.assertEqual(
            self.store.get(task)["state"],
            "done",
        )

    def test_duplicate_claim_denied(self):
        task = self.task()

        self.store.approve(task, "Dakota")
        self.store.claim(task, "RCC-1")

        with self.assertRaises(PermissionError):
            self.store.claim(task, "RCC-2")

    def test_modified_task_denied(self):
        task = self.task()

        self.store.approve(task, "Dakota")

        db = self.store.connect()

        try:
            with db:
                db.execute(
                    """
                    UPDATE tasks
                    SET target='changed.txt'
                    WHERE task_id=?
                    """,
                    (task,),
                )
        finally:
            db.close()

        with self.assertRaises(PermissionError):
            self.store.claim(task, "RCC")

        self.assertEqual(
            self.store.get(task)["state"],
            "proposed",
        )

    def test_stranded_claim_unknown(self):
        task = self.task()

        self.store.approve(task, "Dakota")
        self.store.claim(task, "RCC")

        db = self.store.connect()

        try:
            with db:
                db.execute(
                    """
                    UPDATE tasks
                    SET claimed_at=?
                    WHERE task_id=?
                    """,
                    (
                        "2000-01-01T00:00:00+00:00",
                        task,
                    ),
                )
        finally:
            db.close()

        self.assertEqual(
            self.store.expire_claims(),
            1,
        )

        self.assertEqual(
            self.store.get(task)["state"],
            "unknown",
        )

        with self.assertRaises(PermissionError):
            self.store.claim(task, "RCC")


if __name__ == "__main__":
    unittest.main()