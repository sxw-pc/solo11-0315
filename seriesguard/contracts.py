"""Manage independently authorized label budgets and clock-bound mappings."""
from .codec import (canonical, choice, fail, handlers, identifier, insert_new, loads,
                    natural, positive, require, row, sequence, text)
from .cohorts import get_dataset, labels, window_dataset

OPERATIONS, operation = handlers()


def authorize(db, dataset, owner, role):
    binding = row(db, "SELECT owner FROM contract_authorities WHERE dataset=? AND role=?", dataset, role)
    if binding is None or binding["owner"] != owner:
        fail("authority_required", role=role)


@operation("contract.grant", dataset=identifier, owner=identifier, role=choice("label-admin", "export-admin"))
def grant(db, dataset, owner, role):
    get_dataset(db, dataset)
    insert_new(db, "authority_conflict", "INSERT INTO contract_authorities VALUES (?,?,?)", dataset, owner, role)
    return {"status": "authority_bound", "role": role}


def grouping(value):
    return sorted(sequence(value, identifier, limit=20, unique=True))


@operation("contract.activate", dataset=identifier, owner=identifier, version=positive,
           start_window=natural, cap=positive, tiers=lambda x: sequence(x, grouping, limit=12, unique=True),
           protected=lambda x: sequence(x, labels, limit=40, unique=True))
def activate(db, dataset, owner, version, start_window, cap, tiers, protected):
    fields = set(loads(window_dataset(db, dataset, start_window)["dimensions"]))
    authorize(db, dataset, owner, "label-admin")
    prior = row(db, "SELECT version,start_window FROM label_contracts WHERE dataset=? ORDER BY version DESC", dataset)
    if version != (prior["version"] + 1 if prior else 1) or (prior and start_window <= prior["start_window"]):
        fail("contract_order")
    if any(set(tier) >= fields or not set(tier) <= fields for tier in tiers):
        fail("invalid_grouping_keys")
    if any(not set(later) < set(earlier) for earlier, later in zip(tiers, tiers[1:])):
        fail("non_nested_groupings")
    if any(not set(selector) <= fields for selector in protected):
        fail("invalid_protection_selector")
    db.execute("INSERT INTO label_contracts VALUES (?,?,?,?,?,?)",
               (dataset, version, start_window, cap, canonical(tiers), canonical(protected)))
    return {"status": "contract_active", "version": version}


def aliases(value):
    if type(value) is not dict or len(value) > 20:
        fail("invalid_aliases")
    result = {}
    for key, replacements in value.items():
        if type(replacements) is not dict or not 1 <= len(replacements) <= 100:
            fail("invalid_alias_entries")
        result[identifier(key)] = {text(raw, 100): text(bucket, 100) for raw, bucket in replacements.items()}
    return result


@operation("contract.mapping", dataset=identifier, owner=identifier, contract_version=positive,
           version=positive, starts=natural, expires=positive, replacements=aliases)
def mapping(db, dataset, owner, contract_version, version, starts, expires, replacements):
    authorize(db, dataset, owner, "label-admin")
    record = require(db, "unknown_contract", "SELECT tiers FROM label_contracts WHERE dataset=? AND version=?",
                     dataset, contract_version)
    usable = {key for tier in loads(record["tiers"]) for key in tier}
    if not set(replacements) <= usable or starts >= expires:
        fail("invalid_mapping_scope")
    prior = row(db, """SELECT version,starts FROM label_mappings WHERE dataset=? AND contract_version=?
                       ORDER BY version DESC LIMIT 1""", dataset, contract_version)
    if version != (prior["version"] + 1 if prior else 1) or (prior and starts <= prior["starts"]):
        fail("mapping_order")
    db.execute("INSERT INTO label_mappings VALUES (?,?,?,?,?,?,NULL)",
               (dataset, contract_version, version, starts, expires, canonical(replacements)))
    return {"status": "mapping_defined", "version": version}


@operation("contract.fault", dataset=identifier, owner=identifier, contract_version=positive,
           version=positive, at=natural, reason=text)
def fault(db, dataset, owner, contract_version, version, at, reason):
    authorize(db, dataset, owner, "label-admin")
    key = (dataset, contract_version, version)
    record = require(db, "unknown_mapping", """SELECT * FROM label_mappings
                       WHERE dataset=? AND contract_version=? AND version=?""", *key)
    if record["fault_at"] is not None:
        fail("mapping_already_faulted")
    if not record["starts"] <= at < record["expires"]:
        fail("fault_outside_mapping")
    db.execute("UPDATE label_mappings SET fault_at=? WHERE dataset=? AND contract_version=? AND version=?", (at, *key))
    db.execute("INSERT INTO mapping_events VALUES (?,?,?,?,?)", (*key, at, reason))
    return {"status": "mapping_faulted", "version": version, "at": at}


def policy(db, dataset, window, at):
    contract = require(db, "no_label_contract", """SELECT * FROM label_contracts WHERE dataset=? AND start_window<=?
                       ORDER BY start_window DESC LIMIT 1""", dataset, window)
    active = row(db, """SELECT * FROM label_mappings WHERE dataset=? AND contract_version=? AND starts<=?
                        ORDER BY version DESC LIMIT 1""", dataset, contract["version"], at)
    if active and (at >= active["expires"] or (active["fault_at"] is not None and at >= active["fault_at"])):
        active = None
    return dict(contract), dict(active) if active else None
