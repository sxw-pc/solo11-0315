"""Deterministic JSON and strict command argument validation."""
import hashlib
import json
import re
import sqlite3


class Refusal(ValueError):
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.reason = reason
        self.details = details


def fail(reason, **details):
    raise Refusal(reason, **details)


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(*values):
    return hashlib.sha256(canonical(values).encode("ascii")).hexdigest()


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail("duplicate_json_key", key=key)
        result[key] = value
    return result


def loads(text):
    try:
        return json.loads(text, object_pairs_hook=_object,
                          parse_constant=lambda value: fail("nonfinite_json", value=value))
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, Refusal):
            raise
        fail("invalid_json")


def identifier(value):
    if type(value) is not str or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,79}", value):
        fail("invalid_identifier", value=str(value)[:100])
    return value


def text(value, limit=240):
    if type(value) is not str or not value.strip() or len(value) > limit:
        fail("invalid_text", limit=limit)
    if any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        fail("invalid_text", limit=limit)
    return value


def natural(value):
    if type(value) is not int or not 0 <= value <= 10**12:
        fail("invalid_integer", value=str(value)[:100])
    return value


def positive(value):
    value = natural(value)
    if value == 0:
        fail("expected_positive")
    return value


def choice(*allowed):
    def check(value):
        if value not in allowed:
            fail("invalid_choice", expected=list(allowed))
        return value
    return check


def sequence(value, validate, *, limit=100, unique=False):
    if type(value) is not list or len(value) > limit:
        fail("invalid_list", limit=limit)
    items = [validate(entry) for entry in value]
    if unique and len({canonical(item) for item in items}) != len(items):
        fail("duplicate_list_element")
    return items


def fields(value, **types):
    if type(value) is not dict:
        fail("expected_object")
    missing = sorted(types.keys() - value.keys())
    extra = sorted(value.keys() - types.keys())
    if missing or extra:
        fail("invalid_fields", missing=missing, extra=extra)
    output = {}
    for key, check in types.items():
        try:
            output[key] = check(value[key])
        except Refusal as exc:
            exc.details.setdefault("field", key)
            raise
    return output


def handlers():
    registry = {}

    def operation(name, **types):
        def register(fn):
            if name in registry:
                raise RuntimeError(f"Duplicate operation {name}")

            def apply(db, payload):
                return fn(db, **fields(payload, **types))

            registry[name] = apply
            return fn
        return register

    return registry, operation


def row(db, sql, *args):
    return db.execute(sql, args).fetchone()


def rows(db, sql, *args):
    return db.execute(sql, args).fetchall()


def require(db, reason, sql, *args):
    found = row(db, sql, *args)
    if found is None:
        fail(reason)
    return found


def insert_new(db, reason, sql, *args):
    try:
        db.execute(sql, args)
    except sqlite3.IntegrityError as exc:
        if exc.sqlite_errorname not in ("SQLITE_CONSTRAINT_PRIMARYKEY", "SQLITE_CONSTRAINT_UNIQUE"):
            raise
        fail(reason)
