"""Observe disjoint source partitions and fence sealed window corrections."""
from .codec import (canonical, fail, handlers, identifier, insert_new, loads, natural,
                    positive, require, row, rows, sequence, text)

OPERATIONS, operation = handlers()


def labels(value):
    if type(value) is not dict or not 1 <= len(value) <= 20:
        fail("invalid_labels")
    return {identifier(key): text(label, 100) for key, label in value.items()}


def optional_amount(value):
    return None if value is None else natural(value)


def get_dataset(db, dataset):
    return require(db, "unknown_dataset", "SELECT * FROM datasets WHERE name=?", dataset)


def window_dataset(db, dataset, window):
    record = get_dataset(db, dataset)
    if window % record["window_size"]:
        fail("misaligned_window", size=record["window_size"])
    return record


@operation("cohort.create", dataset=identifier, dimensions=lambda x: sequence(x, identifier, limit=20, unique=True),
           window_size=positive)
def create(db, dataset, dimensions, window_size):
    if not dimensions:
        fail("empty_dimensions")
    insert_new(db, "dataset_exists", "INSERT INTO datasets VALUES (?,?,?)",
               dataset, canonical(sorted(dimensions)), window_size)
    return {"dataset": dataset, "dimensions": sorted(dimensions)}


@operation("cohort.enroll", dataset=identifier, partition=identifier, operator=identifier)
def enroll(db, dataset, partition, operator):
    get_dataset(db, dataset)
    if row(db, "SELECT 1 FROM cohort_windows WHERE dataset=?", dataset):
        fail("roster_frozen")
    insert_new(db, "partition_exists", "INSERT INTO collectors VALUES (?,?,?)", dataset, partition, operator)
    return {"status": "partition_enrolled", "partition": partition}


def get_partition(db, dataset, partition, operator):
    record = require(db, "unknown_partition", "SELECT * FROM collectors WHERE dataset=? AND partition=?",
                     dataset, partition)
    if record["operator"] != operator:
        fail("collector_not_authorized")


def get_window(db, dataset, partition, window):
    return row(db, "SELECT generation,sealed FROM cohort_windows WHERE dataset=? AND partition=? AND window=?",
               dataset, partition, window)


def ensure_window(db, dataset, partition, window, generation):
    current = get_window(db, dataset, partition, window)
    if current is None and generation == 1:
        db.execute("INSERT INTO cohort_windows VALUES (?,?,?,1,0)", (dataset, partition, window))
        return get_window(db, dataset, partition, window)
    if current is None or current["generation"] != generation:
        fail("generation_fenced", current=current["generation"] if current else 1)
    return current


@operation("cohort.observe", dataset=identifier, partition=identifier, operator=identifier,
           window=natural, generation=positive, tags=labels, previous=natural, amount=optional_amount)
def observe(db, dataset, partition, operator, window, generation, tags, previous, amount):
    meta = window_dataset(db, dataset, window)
    get_partition(db, dataset, partition, operator)
    if sorted(tags) != loads(meta["dimensions"]):
        fail("dimension_mismatch", expected=loads(meta["dimensions"]))
    state = ensure_window(db, dataset, partition, window, generation)
    if state["sealed"]:
        fail("cohort_sealed")
    identity = canonical(tags)
    key = (dataset, partition, window, identity)
    old = row(db, """SELECT revision,amount FROM contributions
                     WHERE dataset=? AND partition=? AND window=? AND identity=?""", *key)
    if previous != (old["revision"] if old else 0):
        fail("revision_fenced", current=old["revision"] if old else 0)
    if old is None and amount is None:
        fail("no_contribution_to_withdraw")
    if old is not None and amount == old["amount"]:
        return {"status": "unchanged_contribution", "revision": previous}
    revision = previous + 1
    db.execute("""INSERT INTO contributions VALUES (?,?,?,?,?,?)
                  ON CONFLICT(dataset,partition,window,identity) DO UPDATE
                  SET revision=excluded.revision,amount=excluded.amount""", (*key, revision, amount))
    db.execute("INSERT INTO contribution_edits VALUES (?,?,?,?,?,?,?)", (*key, revision, generation, amount))
    status = "contribution_withdrawn" if amount is None else "contribution_recorded"
    return {"status": status, "revision": revision}


@operation("cohort.seal", dataset=identifier, partition=identifier, operator=identifier,
           window=natural, generation=positive)
def seal(db, dataset, partition, operator, window, generation):
    window_dataset(db, dataset, window)
    get_partition(db, dataset, partition, operator)
    ensure_window(db, dataset, partition, window, generation)
    db.execute("UPDATE cohort_windows SET sealed=1 WHERE dataset=? AND partition=? AND window=?",
               (dataset, partition, window))
    return {"status": "cohort_sealed", "generation": generation}


@operation("cohort.reopen", dataset=identifier, partition=identifier, operator=identifier,
           window=natural, generation=positive)
def reopen(db, dataset, partition, operator, window, generation):
    window_dataset(db, dataset, window)
    get_partition(db, dataset, partition, operator)
    state = get_window(db, dataset, partition, window)
    if state is None or state["generation"] != generation:
        fail("generation_fenced", current=state["generation"] if state else 1)
    if not state["sealed"]:
        fail("cohort_already_open")
    db.execute("UPDATE cohort_windows SET generation=?,sealed=0 WHERE dataset=? AND partition=? AND window=?",
               (generation + 1, dataset, partition, window))
    return {"status": "cohort_reopened", "generation": generation + 1}


def evidence(db, dataset, window):
    partitions = rows(db, """SELECT c.partition,w.generation,w.sealed FROM collectors c
                              LEFT JOIN cohort_windows w ON w.dataset=c.dataset
                                AND w.partition=c.partition AND w.window=?
                              WHERE c.dataset=? ORDER BY c.partition""", window, dataset)
    if not partitions:
        fail("cohort_roster_empty")
    contributions = rows(db, """SELECT partition,identity,revision,amount FROM contributions
                                 WHERE dataset=? AND window=? ORDER BY partition,identity""", dataset, window)
    return [dict(partition) for partition in partitions], [dict(item) for item in contributions]
