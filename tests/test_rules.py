from itertools import permutations

from seriesguard.allocation import partition
from seriesguard.codec import canonical
from tests.support import DiskCase


class AllocationTests(DiskCase):
    def test_partition_is_order_independent_and_raw_and_bucket_names_do_not_collide(self):
        merged = [{"identity": canonical(tags), "amount": amount} for tags, amount in [
            ({"site": "a", "path": "read"}, 2), ({"site": "a", "path": "write"}, 3),
            ({"site": "view", "path": "read"}, 5), ({"site": "a", "path": "admin"}, 7)]]
        args = (["site"], [{"site": "a", "path": "admin"}], {"site": {"a": "view"}})
        for ordering in permutations(merged):
            manifest = partition(ordering, *args)
            self.assertEqual(len(manifest), 3)
            self.assertEqual(sum(series["amount"] for series in manifest), 17)
            self.assertEqual(manifest, partition(merged, *args))
        projected = [x["identity"]["tags"]["site"] for x in manifest if x["identity"]["type"] == "group"]
        self.assertCountEqual(projected, [["bucket", "view"], ["raw", "view"]])

    def test_contract_rejects_non_nested_groupings_and_start_regression(self):
        self.fixture()
        args = {"dataset": "signal", "owner": "labels", "version": 2, "start_window": 10, "cap": 2,
                "tiers": [["path"], ["site"]], "protected": []}
        self.send("contract.activate", "non_nested_groupings", **args)
        self.send("contract.activate", "authority_required", **{**args, "owner": "billing-owner"})
        self.send("contract.activate", "contract_order", **{**args, "start_window": 0})
        result = self.send("contract.activate", **{**args, "tiers": [["path"], []]})
        self.assertEqual(result["version"], 2)
        historical = self.send("export.prepare", route="bulk", owner="bulk-owner", window=0, at=30)
        self.assertEqual(historical["contract_version"], 1)
        self.assertEqual(self.read("SELECT version,start_window FROM label_contracts ORDER BY version"), [(1, 0), (2, 10)])

    def test_empty_and_unsealed_cohorts_differ_and_restore_does_not_drop_zero(self):
        self.fixture()
        base = {"dataset": "signal", "window": 10, "generation": 1}
        for name in ("east", "west"):
            self.send("cohort.seal", **base, operator=f"{name}-agent", partition=name)
        route = {"route": "bulk", "owner": "bulk-owner", "window": 10}
        self.assertEqual(self.send("export.prepare", **route, at=19)["status"], "window_open")
        exact = self.send("export.prepare", **route, at=20)
        self.assertEqual((exact["status"], exact["manifest"]), ("exact_export", []))
        self.send("cohort.reopen", **base, partition="east", operator="east-agent")
        pending = self.send("export.prepare", **route, at=20)
        self.assertEqual((pending["status"], pending["evidence"]["pending"]), ("awaiting_seals", ["east"]))
        edit = {**base, "generation": 2, "partition": "east", "operator": "east-agent"}
        tags = {"site": "critical", "path": "admin"}
        self.send("cohort.observe", **edit, tags=tags, previous=0, amount=0)
        self.send("cohort.observe", "revision_fenced", **edit, tags=tags, previous=0, amount=2)
        self.send("cohort.observe", **edit, tags=tags, previous=1, amount=None)
        self.send("cohort.observe", **edit, tags=tags, previous=2, amount=0)
        self.send("cohort.seal", **edit)
        exact = self.send("export.prepare", **route, at=20)
        self.assertEqual(exact["manifest"], [{"identity": {"type": "exact", "tags": tags}, "amount": 0, "raw_series": 1}])
        self.assert_rebuilt()

    def test_route_owner_and_predecessor_are_independently_fenced(self):
        self.fixture()
        route = {"route": "bulk", "owner": "bulk-owner", "window": 0}
        self.send("export.prepare", "route_owner_required", **{**route, "owner": "billing-owner"}, at=29)
        self.send("export.prepare", "export_clock_regression", **route, at=25)
        prep = self.send("export.prepare", **route, at=29)
        self.send("export.apply", "export_predecessor_fenced", **route, revision=prep["revision"], predecessor=3, at=29)
        state = self.send("export.inspect", **route)
        self.assertEqual((state["revision"], state["total"]), (4, 95))
        self.send("export.apply", "receipt_predecessor_conflict", **route, revision=4, predecessor=0, at=30)
        result = self.send("export.apply", **route, revision=prep["revision"], predecessor=4, at=29)
        self.assertEqual((result["retained"], result["removed"], result["upserts"]), (3, [], []))
        self.assert_rebuilt()
