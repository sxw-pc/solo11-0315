from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from seriesguard.__main__ import FIXTURES, execute_fixture
from seriesguard.audit import replay
from seriesguard.store import command, materialize, open_store, submit


class DiskCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.database = self.directory / "work.sqlite"
        self.db = open_store(self.database)
        self.addCleanup(self.close)
        self.serial = 0

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def restart(self):
        self.close()
        self.db = open_store(self.database)

    def fixture(self, name="demo"):
        output = execute_fixture(self.db, FIXTURES / f"{name}.jsonl")
        return {entry["id"]: entry["result"] for entry in output["results"]}

    def send(self, action, reason=None, command_id=None, **payload):
        self.serial += 1
        envelope = command(action, command_id or f"test-{self.serial}", payload)
        result = submit(self.db, envelope)
        self.assertEqual(result["ok"], reason is None, result)
        if reason is not None:
            self.assertEqual(result["reason"], reason, result)
        return result

    def read(self, sql, *args):
        return [tuple(item) for item in self.db.execute(sql, args)]

    def copy_db(self, name):
        copy = self.directory / (name + ".sqlite")
        with closing(sqlite3.connect(copy)) as target:
            self.db.backup(target)
        return copy

    def assert_rebuilt(self):
        actual = materialize(self.db)
        destination = self.directory / "replayed.sqlite"
        outcome = replay(self.database, rebuild=destination)
        self.assertTrue(outcome["verified"], outcome)
        self.assertGreater(outcome["commands"], 0)
        self.assertEqual(outcome["differences"], [])
        with closing(open_store(destination)) as rebuilt:
            self.assertEqual(materialize(rebuilt), actual)
        return outcome
