from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import subprocess
import sys

from seriesguard.audit import replay
from seriesguard.codec import Refusal, loads
from seriesguard.store import open_store, submit
from tests.support import DiskCase


class ReplayTests(DiskCase):
    def cli(self, path, *args):
        process = subprocess.run([sys.executable, "-B", "-m", "seriesguard", "--db", str(path), *args],
                                 capture_output=True, text=True, encoding="utf-8", check=False)
        return process.returncode, json.loads(process.stdout)

    def mutate_copy(self, name, sql):
        altered = self.copy_db(name)
        with closing(sqlite3.connect(altered)) as db, db:
            db.execute(sql)
        return altered

    def test_offline_audit_reports_actual_materialization_loss(self):
        self.fixture()
        self.assert_rebuilt()
        changed = self.mutate_copy("missing-business", "DELETE FROM export_inventory WHERE rowid=(SELECT MIN(rowid) FROM export_inventory)")
        code, data = self.cli(changed, "audit")
        self.assertEqual(code, 2)
        self.assertFalse(data["verified"])
        self.assertIn(("business_state", "export_inventory"), [(x["kind"], x.get("table")) for x in data["differences"]])
        self.assertTrue(replay(self.database)["verified"])

    def test_offline_audit_reports_changed_original_command(self):
        self.fixture()
        altered = self.mutate_copy("changed-raw", "UPDATE command_journal SET raw='{}' WHERE seq=1")
        code, data = self.cli(altered, "audit")
        self.assertEqual(code, 2)
        self.assertFalse(data["verified"])
        kinds = {item["kind"] for item in data["differences"]}
        self.assertIn("journal_seal", kinds)
        self.assertIn("command_replay", kinds)
        self.assertIn("business_state", kinds)

    def test_offline_audit_recomputes_result_independently(self):
        self.fixture()
        altered = self.mutate_copy("changed-result", "UPDATE command_journal SET result='{}' WHERE seq=1")
        code, data = self.cli(altered, "audit")
        self.assertEqual(code, 2)
        self.assertFalse(data["verified"])
        self.assertEqual({x["kind"] for x in data["differences"]}, {"journal_seal", "decision_result"})
        self.assertEqual(data["rebuilt_state_digest"], replay(self.database)["rebuilt_state_digest"])

    def test_idempotency_with_two_writers_and_raw_identity_collision(self):
        self.fixture()
        raw = loads(self.read("SELECT raw FROM command_journal WHERE seq=1")[0][0])
        changed = {**raw, "payload": {}}
        with self.assertRaisesRegex(Refusal, "command_id_reused"):
            submit(self.db, changed)
        baseline = self.read("SELECT COUNT(*) FROM command_journal")
        def retry(_):
            with closing(open_store(self.database)) as worker:
                return submit(worker, raw)
        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = executor.map(retry, range(2))
        self.assertEqual(first, second)
        self.assertEqual(self.read("SELECT COUNT(*) FROM command_journal"), baseline)
        self.assertTrue(replay(self.database)["verified"])

    def test_unknown_schema_and_missing_audit_are_read_only(self):
        foreign = self.directory / "foreign.sqlite"
        with closing(sqlite3.connect(foreign)) as db, db:
            db.execute("CREATE TABLE other(x)")
            db.execute("INSERT INTO other VALUES (12)")
        before = foreign.read_bytes()
        self.assertEqual(self.cli(foreign, "init")[1]["reason"], "unsupported_database")
        self.assertEqual(foreign.read_bytes(), before)
        absent = self.directory / "absent.sqlite"
        self.assertEqual(self.cli(absent, "audit")[0], 2)
        self.assertFalse(absent.exists())

    def test_fixture_replay_is_idempotent_and_rebuild_preserves_existing_destination(self):
        expected = self.fixture()
        self.restart()
        self.assertEqual(self.fixture(), expected)
        self.assert_rebuilt()
        file = self.directory / "existing.sqlite"
        file.write_bytes(b"retained")
        report = replay(self.database, rebuild=file)
        self.assertFalse(report["verified"])
        self.assertEqual(file.read_bytes(), b"retained")

    def test_duplicate_json_key_is_rejected(self):
        with self.assertRaisesRegex(Refusal, "duplicate_json_key"):
            loads('{"x":1,"x":2}')
        with self.assertRaisesRegex(Refusal, "nonfinite_json"):
            loads('{"x":NaN}')
