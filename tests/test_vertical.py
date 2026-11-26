import json
import sqlite3

from seriesguard.__main__ import FIXTURES
from seriesguard.codec import loads
from seriesguard.store import submit
from tests.support import DiskCase


class ExportPaths(DiskCase):
    def staging(self, name, from_end):
        records = [loads(line) for line in (FIXTURES / f"{name}.jsonl").read_text().splitlines()]
        results = [submit(self.db, item["input"]) for item in records[:-from_end]]
        self.assertTrue(results)
        self.restart()
        return [item["input"] for item in records[-from_end:]]

    def inventory(self):
        return [(json.loads(identity), amount) for identity, amount in self.read(
            "SELECT identity,amount FROM export_inventory WHERE route='bulk' ORDER BY identity")]

    def test_expiry_retracts_before_replacement_and_two_authorities_diverge(self):
        tail = self.staging("demo", 12)
        self.assertEqual(submit(self.db, tail[0])["status"], "cap_blocked")
        self.assertEqual(submit(self.db, tail[1])["total"], 0)
        self.assertEqual(submit(self.db, tail[2])["status"], "coarsened_export")
        self.assertEqual(submit(self.db, tail[3])["reason"], "export_basis_changed")
        initial = self.inventory()
        self.assertEqual(sum(value for _, value in initial), 95)
        self.assertEqual(self.read("SELECT revision,status FROM export_heads WHERE route='billing'"), [(1, "cap_blocked")])
        for entry in tail[4:7]:
            withdrawal = submit(self.db, entry)
        self.assertEqual(withdrawal["removed"], [identity for identity, _ in initial])
        self.assertEqual(self.inventory(), [])
        for entry in tail[7:]:
            final = submit(self.db, entry)
        self.assertEqual((final["revision"], final["total"]), (4, 95))
        self.assertNotEqual(initial, self.inventory())
        self.assertEqual(self.assert_rebuilt()["business_rows"]["export_receipts"], 4)

    def test_fault_stales_a_plan_and_atomic_sink_failure_can_retry_same_original(self):
        tail = self.staging("mapping-fault", 10)
        for entry in tail[:6]:
            submit(self.db, entry)
        prior = self.inventory()
        self.assertTrue(prior)
        self.db.execute("""CREATE TRIGGER unavailable_sink BEFORE INSERT ON export_receipts
                          BEGIN SELECT RAISE(ABORT, 'offline export sink'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "offline export sink"):
            submit(self.db, tail[6])
        self.assertEqual(self.inventory(), prior)
        self.assertEqual(self.read("SELECT revision FROM export_heads"), [(1,)])
        self.assertFalse(self.read("SELECT 1 FROM command_journal WHERE id=?", tail[6]["id"]))
        self.db.execute("DROP TRIGGER unavailable_sink")
        self.restart()
        self.assertEqual(submit(self.db, tail[6])["total"], 0)
        self.assertEqual(self.inventory(), [])
        for entry in tail[7:]:
            submit(self.db, entry)
        # Reuse prefix and append any commands after the staged split point.
        self.fixture("mapping-fault")
        self.assertEqual(sum(value for _, value in self.inventory()), 95)
        self.assert_rebuilt()

    def test_reopening_fences_old_writes_and_reissue_uses_corrected_cohort(self):
        result = self.fixture("cohort-reopen")
        self.restart()
        decisions = [value.get("decision") for value in result.values()]
        self.assertIn("awaiting_seals", decisions)
        self.assertTrue(any(x.get("reason") == "generation_fenced" for x in result.values()))
        self.assertEqual(sum(value for _, value in self.inventory()), 91)
        self.assertEqual(self.read("SELECT generation,revision,amount FROM contribution_edits WHERE revision=2"), [(2, 2, 1)])
        self.assertEqual(self.read("SELECT revision,predecessor FROM export_receipts ORDER BY revision"), [(1, 0), (2, 1), (3, 2)])
        self.assert_rebuilt()
