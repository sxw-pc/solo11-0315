"""Offline JSON CLI. Commands have explicit caller-supplied identities."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .audit import replay
from .codec import Refusal, loads
from .service import OPERATIONS, TITLE
from .store import connect, materialize, open_store, submit, transaction, command


FIXTURES = Path(__file__).with_name("fixtures")


def execute_fixture(db, filename):
    entries = []
    for line_number, line in enumerate(filename.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            record = loads(line)
            if type(record) is not dict or set(record) != {"input", "expect"}:
                raise Refusal("invalid_fixture_record")
            value = submit(db, record["input"])
            if any(value.get(key) != expected for key, expected in record["expect"].items()):
                raise Refusal("fixture_expectation", expected=record["expect"], actual=value)
        except Refusal as exc:
            raise Refusal(exc.reason, line=line_number, **exc.details) from exc
        entries.append({"id": record["input"]["id"], "result": value})
    return {"fixture": filename.name, "commands": len(entries), "results": entries}


def parse():
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--db", required=True, help="Path to the SQLite database")
    commands = parser.add_subparsers(dest="cmd", required=True)
    audit = commands.add_parser("audit", help="Rebuild in memory and compare decisions and business rows")
    audit.add_argument("--rebuild", type=Path, help="Write verified replay to a new database path")
    state = commands.add_parser("state", help="Read actual persisted business rows")
    state.add_argument("table", nargs="?")
    commands.add_parser("init", help="Create the database schema")
    demo = commands.add_parser("demo", help="Run an included deterministic scenario")
    demo.add_argument("fixture", nargs="?", default="demo", choices=sorted(f.stem for f in FIXTURES.glob("*.jsonl")))
    apply = commands.add_parser("apply", help="Apply a JSONL scenario with expected results")
    apply.add_argument("file", type=Path)
    for subsystem in sorted({key.split(".")[0] for key in OPERATIONS}):
        entry = commands.add_parser(subsystem)
        entry.add_argument("operation", choices=sorted(key.split(".")[1] for key in OPERATIONS
                                                        if key.startswith(subsystem + ".")))
        entry.add_argument("id", help="Idempotency key")
        body = entry.add_mutually_exclusive_group(required=True)
        body.add_argument("--json", help="Operation payload as JSON")
        body.add_argument("--file", type=Path, help="Operation payload from a UTF-8 file")
    return parser.parse_args()


def main():
    args = parse()
    status = 0
    try:
        if args.cmd == "audit":
            result = replay(args.db, rebuild=args.rebuild)
            status = 0 if result["verified"] else 2
        elif args.cmd == "state":
            with closing(connect(args.db, readonly=True)) as db, transaction(db, "DEFERRED"):
                data = materialize(db)
                if args.table is not None and args.table not in data:
                    raise Refusal("unknown_table", table=args.table)
                result = data if args.table is None else {args.table: data[args.table]}
        else:
            with closing(open_store(args.db)) as db:
                if args.cmd == "init":
                    result = {"initialized": True}
                elif args.cmd in ("demo", "apply"):
                    file = args.file if args.cmd == "apply" else FIXTURES / (args.fixture + ".jsonl")
                    result = execute_fixture(db, file)
                else:
                    raw = args.file.read_text(encoding="utf-8") if args.file else args.json
                    result = submit(db, command(f"{args.cmd}.{args.operation}", args.id, loads(raw)))
                    status = 0 if result["ok"] else 2
    except Refusal as exc:
        result = {"ok": False, "reason": exc.reason, **exc.details}
        status = 2
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        result = {"ok": False, "reason": "operation_failed", "detail": str(exc)}
        status = 2
    print(json.dumps(result, sort_keys=True, ensure_ascii=True, indent=2))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
