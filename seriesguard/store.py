"""Transaction boundary for original commands and materialized decisions."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3

from .codec import Refusal, canonical, digest, fail, fields, identifier, loads
from .service import APPLICATION_ID, OPERATIONS


SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
GENESIS = "0" * 64


def connect(filename, *, readonly=False):
    target = Path(filename).resolve().as_uri() + "?mode=ro" if readonly else filename
    db = sqlite3.connect(target, uri=readonly, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@contextmanager
def transaction(db, mode="IMMEDIATE"):
    db.execute(f"BEGIN {mode}")
    try:
        yield
    except BaseException:
        db.rollback()
        raise
    else:
        db.commit()


def identify(db):
    return tuple(db.execute(f"PRAGMA {name}").fetchone()[0]
                 for name in ("application_id", "user_version"))


def open_store(filename):
    db = connect(filename)
    try:
        with transaction(db):
            version = identify(db)
            if version == (0, 0) and not db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                statement = ""
                for line in SCHEMA.splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        db.execute(statement)
                        statement = ""
                if statement.strip():
                    raise RuntimeError("Incomplete schema")
                db.execute(f"PRAGMA application_id={APPLICATION_ID}")
                db.execute("PRAGMA user_version=1")
            elif version != (APPLICATION_ID, 1):
                fail("unsupported_database", identity=list(version))
    except BaseException:
        db.close()
        raise
    return db


def command(action, command_id, payload):
    return {"action": action, "id": command_id, "payload": payload}


def submit(db, envelope):
    normalized = fields(envelope, action=identifier, id=identifier, payload=lambda obj: obj)
    action, command_id, payload = (normalized[key] for key in ("action", "id", "payload"))
    if action not in OPERATIONS:
        fail("unknown_operation", operation=action)
    raw = canonical(normalized)
    with transaction(db):
        existing = db.execute("SELECT raw,result FROM command_journal WHERE id=?", (command_id,)).fetchone()
        if existing:
            if existing["raw"] != raw:
                fail("command_id_reused", id=command_id)
            return loads(existing["result"])

        previous = db.execute("SELECT seq,seal FROM command_journal ORDER BY seq DESC LIMIT 1").fetchone()
        seq, prior = (previous["seq"] + 1, previous["seal"]) if previous else (1, GENESIS)
        db.execute("SAVEPOINT business")
        try:
            result = {"ok": True, **OPERATIONS[action](db, payload)}
        except Refusal as exc:
            db.execute("ROLLBACK TO business")
            result = {"ok": False, "reason": exc.reason, **exc.details}
        finally:
            db.execute("RELEASE business")
        packed = canonical(result)
        seal = digest(prior, seq, command_id, raw, packed)
        db.execute("INSERT INTO command_journal VALUES (?,?,?,?,?)", (seq, command_id, raw, packed, seal))
    return result


def tables(db):
    return [item[0] for item in db.execute("""
        SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'
          AND name <> 'command_journal' ORDER BY name
    """)]


def quote(identifier_value):
    return '"' + identifier_value.replace('"', '""') + '"'


def materialize(db):
    snapshot = {}
    for name in tables(db):
        cursor = db.execute(f"SELECT * FROM {quote(name)}")
        columns = [column[0] for column in cursor.description]
        data = [dict(value) for value in cursor.fetchall()]
        data.sort(key=canonical)
        snapshot[name] = {"columns": columns, "rows": data}
    return snapshot
