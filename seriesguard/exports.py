"""Publish full-replacement series manifests with predecessor receipts."""
from .allocation import evaluate
from .codec import (canonical, choice, fail, handlers, identifier, insert_new, loads,
                    natural, positive, require, row, rows)
from .cohorts import get_dataset, window_dataset
from .contracts import authorize

OPERATIONS, operation = handlers()


@operation("export.route", route=identifier, dataset=identifier, admin=identifier, owner=identifier,
           mode=choice("exact", "adaptive"), cap=positive)
def route(db, route, dataset, admin, owner, mode, cap):
    get_dataset(db, dataset)
    authorize(db, dataset, admin, "export-admin")
    if row(db, "SELECT 1 FROM contract_authorities WHERE dataset=? AND owner=?", dataset, owner):
        fail("route_owner_conflicts_with_admin")
    insert_new(db, "route_or_owner_exists", "INSERT INTO export_routes VALUES (?,?,?,?,?)",
               route, dataset, owner, mode, cap)
    return {"status": "route_bound", "route": route, "mode": mode}


def authorized_route(db, route, owner):
    binding = require(db, "unknown_route", "SELECT * FROM export_routes WHERE name=?", route)
    if binding["owner"] != owner:
        fail("route_owner_required")
    return binding


def get_head(db, route, window):
    return row(db, "SELECT * FROM export_heads WHERE route=? AND window=?", route, window)


def check_clock(head, at):
    if head is not None and at < head["checked_at"]:
        fail("export_clock_regression", current=head["checked_at"])


@operation("export.prepare", route=identifier, owner=identifier, window=natural, at=natural)
def prepare(db, route, owner, window, at):
    binding = authorized_route(db, route, owner)
    check_clock(get_head(db, route, window), at)
    plan = evaluate(db, binding, window, at)
    revision = row(db, "SELECT COALESCE(MAX(revision),0)+1 FROM export_plans WHERE route=? AND window=?",
                   route, window)[0]
    db.execute("INSERT INTO export_plans VALUES (?,?,?,?,?,?,?,?,?,?)",
               (route, window, revision, plan["basis"], at, plan["contract_version"], plan["mapping_version"],
                canonical(plan["evidence"]), plan["status"], canonical(plan["manifest"])))
    return {"revision": revision, **plan}


def inventory(db, route, window):
    return {item["identity"]: item["amount"] for item in rows(db, """SELECT identity,amount FROM export_inventory
                                                                 WHERE route=? AND window=?""", route, window)}


def receipt_result(receipt, status):
    return {"status": status, "revision": receipt["revision"], "predecessor": receipt["predecessor"],
            "removed": loads(receipt["removed"]), "upserts": loads(receipt["upserts"]),
            "retained": receipt["retained"]}


@operation("export.apply", route=identifier, owner=identifier, window=natural, revision=positive,
           predecessor=natural, at=natural)
def apply(db, route, owner, window, revision, predecessor, at):
    binding = authorized_route(db, route, owner)
    plan = require(db, "unknown_export_plan", "SELECT * FROM export_plans WHERE route=? AND window=? AND revision=?",
                   route, window, revision)
    receipt = row(db, "SELECT * FROM export_receipts WHERE route=? AND window=? AND revision=?",
                  route, window, revision)
    if receipt is not None:
        if receipt["predecessor"] != predecessor:
            fail("receipt_predecessor_conflict")
        return receipt_result(receipt, "already_exported")
    head = get_head(db, route, window)
    current = head["revision"] if head else 0
    if predecessor != current or revision <= current:
        fail("export_predecessor_fenced", current=current)
    check_clock(head, at)
    if at < plan["checked_at"]:
        fail("apply_before_plan")
    if evaluate(db, binding, window, at)["basis"] != plan["basis"]:
        fail("export_basis_changed")
    actual = inventory(db, route, window)
    previous = {} if head is None else {canonical(item["identity"]): item["amount"] for item in loads(require(
        db, "missing_head_plan", "SELECT manifest FROM export_plans WHERE route=? AND window=? AND revision=?",
        route, window, current)["manifest"])}
    if actual != previous:
        fail("export_inventory_mismatch")
    requested = {canonical(item["identity"]): item["amount"] for item in loads(plan["manifest"])}
    removed = sorted(actual.keys() - requested.keys())
    upserts = {key: amount for key, amount in requested.items() if actual.get(key) != amount}
    retained = len(requested) - len(upserts)
    db.execute("""INSERT INTO export_heads VALUES (?,?,?,?,?)
                  ON CONFLICT(route,window) DO UPDATE SET revision=excluded.revision,
                     checked_at=excluded.checked_at,status=excluded.status""", (route, window, revision, at, plan["status"]))
    db.executemany("DELETE FROM export_inventory WHERE route=? AND window=? AND identity=?",
                   ((route, window, key) for key in removed))
    db.executemany("""INSERT INTO export_inventory VALUES (?,?,?,?) ON CONFLICT(route,window,identity)
                      DO UPDATE SET amount=excluded.amount""", ((route, window, key, val) for key, val in upserts.items()))
    db.execute("INSERT INTO export_receipts VALUES (?,?,?,?,?,?,?)",
               (route, window, revision, predecessor, canonical([loads(key) for key in removed]),
                canonical([{"identity": loads(key), "amount": value} for key, value in sorted(upserts.items())]), retained))
    receipt = require(db, "receipt_missing", "SELECT * FROM export_receipts WHERE route=? AND window=? AND revision=?",
                      route, window, revision)
    return {**receipt_result(receipt, "export_applied"), "decision": plan["status"], "total": sum(requested.values())}


@operation("export.inspect", route=identifier, owner=identifier, window=natural)
def inspect(db, route, owner, window):
    binding = authorized_route(db, route, owner)
    window_dataset(db, binding["dataset"], window)
    head = get_head(db, route, window)
    actual = inventory(db, route, window)
    return {"status": head["status"] if head else "unpublished", "revision": head["revision"] if head else 0,
            "series": [{"identity": loads(key), "amount": value} for key, value in sorted(actual.items())],
            "total": sum(actual.values())}
