"""Synthetic external egress receiver driven by an independent ledger and receipts.

Nothing here opens a network connection. A receiver owns its own SQLite database,
separate from the local series-guard store, so a committed remote write survives
client process restarts and independently of any receipt the client retains.

Two receiver contracts are supported:

* ``atomic``  - one conditional full replacement. The predecessor head must match
  and the old inventory stays servable until the new head becomes effective.
* ``staged``  - every old identity is withdrawn before any new identity is
  installed, so an admitted empty-inventory window exists. Each withdraw/install
  action gets its own receipt proving where responsibility actually moved.

Two delivery failures are distinguished on purpose. ``ReceiptLost`` is raised
*after* the ledger committed: the remote effect is real and durable, only the
receipt delivery failed. ``DeliveryFault`` is raised before any ledger write:
there is no remote state at all and the same idempotency identity may be sent
again safely. An exception without durable remote state never stands in for the
lost-receipt scenario.
"""
import sqlite3

from .codec import canonical, digest, fail


_LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger_intents (
    intent TEXT PRIMARY KEY,
    target TEXT NOT NULL,
    mode TEXT NOT NULL,
    predecessor INTEGER NOT NULL,
    manifest TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('committed','rejected')),
    reason TEXT,
    head_seq INTEGER,
    receipt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger_heads (
    target TEXT PRIMARY KEY,
    seq INTEGER NOT NULL,
    manifest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger_slots (
    target TEXT NOT NULL,
    identity TEXT NOT NULL,
    amount INTEGER NOT NULL,
    PRIMARY KEY(target, identity)
);
CREATE TABLE IF NOT EXISTS ledger_steps (
    target TEXT NOT NULL,
    intent TEXT NOT NULL,
    step INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('withdraw','install')),
    identity TEXT,
    receipt TEXT NOT NULL,
    PRIMARY KEY(target, intent, step)
);
CREATE TABLE IF NOT EXISTS ledger_head_events (
    target TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    note TEXT NOT NULL,
    manifest TEXT NOT NULL,
    PRIMARY KEY(target, seq, ordinal)
);
"""


class DeliveryError(RuntimeError):
    """Base class for synthetic delivery failures."""


class ReceiptLost(DeliveryError):
    """The ledger committed durably but the success receipt never reached the client."""


class DeliveryFault(DeliveryError):
    """The transport failed before the receiver wrote anything."""


def _receipt_id(**parts):
    return digest(parts)[:32]


class SyntheticReceiver:
    """A receiver ledger with a fixed contract mode and a bounded slot capacity."""

    def __init__(self, name, *, mode, capacity=2, lose=(), fail=(), path=None):
        if mode not in ("atomic", "staged"):
            fail("invalid_egress_mode", mode=mode)
        if not isinstance(capacity, int) or capacity <= 0:
            fail("invalid_capacity")
        self.name = name
        self.mode = mode
        self.capacity = capacity
        self.lose_receipts = set(lose)
        self.fail_delivery = set(fail)
        self.db = sqlite3.connect(path or ":memory:", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_LEDGER_SCHEMA)

    def close(self):
        self.db.close()

    def describe(self):
        return {"target": self.name, "mode": self.mode, "capacity": self.capacity}

    # ------------------------------------------------------------------ read
    def query(self, intent):
        """Return the verifiable truth for one idempotency identity.

        A query has no side effects. An identity the ledger has never seen comes
        back as ``unknown``; that absence of evidence must not be read as a commit.
        """
        record = self.db.execute("SELECT * FROM ledger_intents WHERE intent=?", (intent,)).fetchone()
        if record is None:
            return {"state": "unknown", "intent": intent}
        return {"state": record["state"], "intent": intent, "target": record["target"],
                "mode": record["mode"], "predecessor": record["predecessor"],
                "manifest": record["manifest"], "reason": record["reason"],
                "head_seq": record["head_seq"], "receipt": record["receipt"]}

    def head(self, target):
        record = self.db.execute("SELECT * FROM ledger_heads WHERE target=?", (target,)).fetchone()
        if record is None:
            return {"seq": 0, "manifest": "[]"}
        return {"seq": record["seq"], "manifest": record["manifest"]}

    def slots(self, target):
        return [tuple(row) for row in self.db.execute(
            "SELECT identity,amount FROM ledger_slots WHERE target=? ORDER BY identity", (target,))]

    def steps(self, intent):
        return [tuple(row) for row in self.db.execute(
            "SELECT step,action,identity FROM ledger_steps WHERE intent=? ORDER BY step", (intent,))]

    def head_events(self, target, seq):
        return [tuple(row) for row in self.db.execute(
            "SELECT ordinal,note,manifest FROM ledger_head_events WHERE target=? AND seq=? ORDER BY ordinal",
            (target, seq))]

    def intent_count(self):
        return self.db.execute("SELECT COUNT(*) FROM ledger_intents").fetchone()[0]

    # ----------------------------------------------------------------- write
    def submit(self, target, intent, manifest, predecessor, mode):
        """Submit one frozen replacement intent idempotently.

        Returns the canonical receipt on success, a rejection notice on a
        verifiable precondition failure, raises ``ReceiptLost`` after a durable
        commit whose receipt is configured to be lost, or ``DeliveryFault``
        before writing anything.
        """
        if mode != self.mode:
            fail("contract_mode_mismatch", requested=mode, configured=self.mode)
        existing = self.db.execute("SELECT * FROM ledger_intents WHERE intent=?", (intent,)).fetchone()
        if existing is not None:
            # At-least-once retry of a known identity never enters the ledger twice.
            if existing["state"] == "rejected":
                return self.query(intent)
            if intent in self.lose_receipts:
                raise ReceiptLost(intent)
            return self.query(intent)
        if intent in self.fail_delivery:
            # Deliberately no ledger write: a bare exception with no remote state.
            raise DeliveryFault(intent)

        current = self.head(target)
        if predecessor != current["seq"]:
            return self._reject(target, intent, mode, predecessor, manifest, "precondition_failed",
                                current=current["seq"])
        try:
            entries = _entries(manifest)
        except ValueError:
            return self._reject(target, intent, mode, predecessor, manifest, "invalid_manifest")
        if len(entries) > self.capacity:
            return self._reject(target, intent, mode, predecessor, manifest, "capacity_exceeded",
                                capacity=self.capacity)
        if self.mode == "atomic":
            receipt = self._atomic(target, intent, manifest, predecessor, entries)
        else:
            receipt = self._staged(target, intent, manifest, predecessor, entries)
        if intent in self.lose_receipts:
            raise ReceiptLost(intent)
        return receipt

    def _reject(self, target, intent, mode, predecessor, manifest, reason, **details):
        notice = canonical({"state": "rejected", "target": target, "intent": intent, "mode": mode,
                            "predecessor": predecessor, "manifest": manifest, "reason": reason, **details})
        receipt_id = _receipt_id(notice=notice)
        self.db.execute("INSERT INTO ledger_intents VALUES (?,?,?,?,?,?,?,?,?)",
                        (intent, target, mode, predecessor, manifest, "rejected", reason, None,
                         canonical({"notice": notice, "receipt_id": receipt_id})))
        return self.query(intent)

    def _atomic(self, target, intent, manifest, predecessor, entries):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            head_seq = predecessor + 1
            self.db.execute("DELETE FROM ledger_slots WHERE target=?", (target,))
            self.db.executemany("INSERT INTO ledger_slots VALUES (?,?,?)",
                                ((target, key, amount) for key, amount in entries))
            self._upsert_head(target, head_seq, manifest)
            self.db.execute("INSERT INTO ledger_head_events VALUES (?,?,?,?,?)",
                            (target, head_seq, 0, "atomic_replace", manifest))
            receipt = self._receipt(target, intent, "atomic", predecessor, head_seq, manifest, [])
            self.db.execute("INSERT INTO ledger_intents VALUES (?,?,?,?,?,?,?,?,?)",
                            (intent, target, "atomic", predecessor, manifest, "committed", None,
                             head_seq, canonical(receipt)))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return receipt

    def _staged(self, target, intent, manifest, predecessor, entries):
        """Withdraw every old identity first, then install the new ones."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            head_seq = predecessor + 1
            old = {row[0]: row[1] for row in self.db.execute(
                "SELECT identity,amount FROM ledger_slots WHERE target=?", (target,))}
            new = dict(entries)
            step_rows = []
            ordinal = 0
            for key in sorted(old.keys() - new.keys()):
                self.db.execute("DELETE FROM ledger_slots WHERE target=? AND identity=?", (target, key))
                step = self._step_receipt(target, intent, len(step_rows), "withdraw", key)
                step_rows.append(step)
                self.db.execute("INSERT INTO ledger_steps VALUES (?,?,?,?,?,?)",
                                (target, intent, step["step"], "withdraw", key, canonical(step)))
                self.db.execute("INSERT INTO ledger_head_events VALUES (?,?,?,?,?)",
                                (target, head_seq, ordinal, "withdraw",
                                 canonical([{"identity": _loads(key), "amount": amount}
                                            for key, amount in self._slot_pairs(target)])))
                ordinal += 1
            # The admitted intermediate: nothing is servable while installs are pending.
            self.db.execute("INSERT INTO ledger_head_events VALUES (?,?,?,?,?)",
                            (target, head_seq, ordinal, "empty_inventory", "[]"))
            ordinal += 1
            for key, amount in sorted(new.items()):
                if key not in old:
                    self.db.execute("INSERT INTO ledger_slots VALUES (?,?,?)", (target, key, amount))
                    step = self._step_receipt(target, intent, len(step_rows), "install", key)
                    step_rows.append(step)
                    self.db.execute("INSERT INTO ledger_steps VALUES (?,?,?,?,?,?)",
                                    (target, intent, step["step"], "install", key, canonical(step)))
                    self.db.execute("INSERT INTO ledger_head_events VALUES (?,?,?,?,?)",
                                    (target, head_seq, ordinal, "install",
                                     canonical([{"identity": _loads(k), "amount": v}
                                                for k, v in self._slot_pairs(target)])))
                    ordinal += 1
            self._upsert_head(target, head_seq, manifest)
            self.db.execute("INSERT INTO ledger_head_events VALUES (?,?,?,?,?)",
                            (target, head_seq, ordinal, "staged_replace", manifest))
            receipt = self._receipt(target, intent, "staged", predecessor, head_seq, manifest, step_rows)
            self.db.execute("INSERT INTO ledger_intents VALUES (?,?,?,?,?,?,?,?,?)",
                            (intent, target, "staged", predecessor, manifest, "committed", None,
                             head_seq, canonical(receipt)))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return receipt

    def _slot_pairs(self, target):
        return [(row[0], row[1]) for row in self.db.execute(
            "SELECT identity,amount FROM ledger_slots WHERE target=? ORDER BY identity", (target,))]

    def _upsert_head(self, target, seq, manifest):
        self.db.execute("""INSERT INTO ledger_heads VALUES (?,?,?)
                           ON CONFLICT(target) DO UPDATE SET seq=excluded.seq, manifest=excluded.manifest""",
                        (target, seq, manifest))

    def _step_receipt(self, target, intent, step, action, identity):
        slots = self._slot_pairs(target)
        body = {"target": target, "intent": intent, "step": step, "action": action,
                "identity": identity, "slots_after": slots}
        return {**body, "receipt_id": _receipt_id(step=body)}

    def _receipt(self, target, intent, mode, predecessor, head_seq, manifest, steps):
        slots = self._slot_pairs(target)
        body = {"target": target, "intent": intent, "mode": mode, "predecessor": predecessor,
                "head_seq": head_seq, "manifest": manifest, "slots": slots, "steps": steps}
        return {**body, "receipt_id": _receipt_id(receipt=body)}


def _entries(manifest):
    parsed = _loads(manifest)
    if type(parsed) is not list:
        raise ValueError("manifest")
    entries = []
    for item in parsed:
        if type(item) is not dict or "identity" not in item or "amount" not in item:
            raise ValueError("manifest")
        entries.append((canonical(item["identity"]), item["amount"]))
    if len({key for key, _ in entries}) != len(entries):
        raise ValueError("manifest")
    return entries


def _loads(value):
    import json
    return json.loads(value)


# Process-local registry naming the attached synthetic egress targets. Tests attach
# receivers here; production code looks them up by the frozen target identifier.
_EGRESSES = {}


def attach(target, receiver):
    if not isinstance(receiver, SyntheticReceiver):
        fail("not_a_synthetic_receiver")
    _EGRESSES[target] = receiver
    return receiver


def detach(target):
    _EGRESSES.pop(target, None)


def require_egress(target):
    receiver = _EGRESSES.get(target)
    if receiver is None:
        fail("unknown_egress_target", target=target)
    return receiver
