"""Replay original inputs inside a new database and compare business tables."""
from contextlib import closing
import sqlite3

from .codec import Refusal, canonical, digest, loads
from .service import APPLICATION_ID
from .store import GENESIS, connect, identify, materialize, open_store, submit, transaction


def replay(filename, *, rebuild=None):
    """Use a read transaction so journal and materialization share one snapshot."""
    differences = []
    count = 0
    row_counts = {}
    rebuilt_state = None
    try:
        with closing(connect(filename, readonly=True)) as source, transaction(source, "DEFERRED"):
            if identify(source) != (APPLICATION_ID, 1):
                raise Refusal("unsupported_database")
            original = materialize(source)
            row_counts = {name: len(data["rows"]) for name, data in original.items()}
            with closing(open_store(":memory:")) as rebuilt:
                count = _commands(source, rebuilt, differences)
                rebuilt_state = materialize(rebuilt)
                _compare(original, rebuilt_state, differences)
                for violation in source.execute("PRAGMA foreign_key_check"):
                    differences.append({"kind": "foreign_key", "table": violation[0], "rowid": violation[1]})
                if rebuild is not None and not differences:
                    with rebuild.open("xb"):
                        pass
                    with closing(connect(rebuild)) as target:
                        rebuilt.backup(target)
    except (sqlite3.Error, Refusal, OSError, TypeError, ValueError) as exc:
        differences.append({"kind": "audit_error", "detail": str(exc)})
    report = {"verified": not differences, "commands": count, "business_rows": row_counts,
              "differences": differences}
    if rebuilt_state is not None:
        report["rebuilt_state_digest"] = digest(rebuilt_state)
    if rebuild is not None and not differences:
        report["rebuilt_database"] = str(rebuild)
    return report


def _commands(source, rebuilt, differences):
    prior = GENESIS
    count = 0
    query = "SELECT seq,id,raw,result,seal FROM command_journal ORDER BY seq"
    for expected, entry in enumerate(source.execute(query), 1):
        count += 1
        seq, command_id, raw, cached, seal = tuple(entry)
        def report(kind, **details):
            differences.append({"kind": kind, "seq": seq, "id": command_id, **details})

        if seq != expected:
            report("journal_sequence", expected=expected)
        if seal != digest(prior, seq, command_id, raw, cached):
            report("journal_seal")
        prior = seal
        try:
            payload = loads(raw)
            if type(payload) is not dict or payload.get("id") != command_id or canonical(payload) != raw:
                report("journal_identity")
            result = submit(rebuilt, payload)
        except (Refusal, sqlite3.Error, ValueError, TypeError) as exc:
            report("command_replay", detail=str(exc))
            continue
        if cached != canonical(result):
            report("decision_result", rebuilt=result)
    return count


def _compare(original, rebuilt, differences):
    for table in sorted(original.keys() | rebuilt.keys()):
        expected = rebuilt.get(table)
        actual = original.get(table)
        if expected == actual:
            continue
        diff = {"kind": "business_state", "table": table}
        if expected is None or actual is None or expected["columns"] != actual["columns"]:
            diff["schema_changed"] = True
        if expected is not None and actual is not None:
            from collections import Counter
            before = Counter(map(canonical, actual["rows"]))
            after = Counter(map(canonical, expected["rows"]))
            diff["missing_rows"] = sum((after - before).values())
            diff["unexpected_rows"] = sum((before - after).values())
            diff["missing_examples"] = [loads(example) for example in sorted(after - before)[:2]]
            diff["unexpected_examples"] = [loads(example) for example in sorted(before - after)[:2]]
        differences.append(diff)
