"""Allocate a complete sealed cohort to one legal partition of identities."""
from collections import defaultdict

from .codec import canonical, digest, loads
from .cohorts import evidence, window_dataset
from .contracts import policy


def partition(contributions, keys, selectors, replacements):
    totals = defaultdict(int)
    origins = defaultdict(set)
    for contribution in contributions:
        tags = loads(contribution["identity"])
        protected = any(all(tags[key] == value for key, value in selector.items()) for selector in selectors)
        if keys is None or protected:
            identity = canonical({"type": "exact", "tags": tags})
        else:
            grouping = {}
            for key in keys:
                raw = tags[key]
                bucket = replacements.get(key, {}).get(raw)
                grouping[key] = ["raw", raw] if bucket is None else ["bucket", bucket]
            identity = canonical({"type": "group", "tags": grouping})
        totals[identity] += contribution["amount"]
        origins[identity].add(contribution["identity"])
    return [{"identity": loads(identity), "amount": amount, "raw_series": len(origins[identity])}
            for identity, amount in sorted(totals.items())]


def evaluate(db, route, window, at):
    dataset = route["dataset"]
    meta = window_dataset(db, dataset, window)
    contract, mapping = policy(db, dataset, window, at)
    partitions, observed = evidence(db, dataset, window)
    pending = [part["partition"] for part in partitions if not part["sealed"]]
    contributions = [item for item in observed if item["amount"] is not None]
    cap = min(route["cap"], contract["cap"])
    selectors = loads(contract["protected"])
    replacements = loads(mapping["aliases"]) if mapping else {}
    choices = [None] if route["mode"] == "exact" else [None, *loads(contract["tiers"])]
    trials = []
    manifest = []
    status = "awaiting_seals" if pending else "cap_blocked"
    if not pending and at >= window + meta["window_size"]:
        for keys in choices:
            candidate = partition(contributions, keys, selectors, replacements)
            trials.append({"keys": keys, "count": len(candidate)})
            if len(candidate) <= cap:
                manifest = candidate
                status = "exact_export" if keys is None else "coarsened_export"
                break
    elif not pending:
        status = "window_open"
    evidence_summary = {"pending": pending, "trials": trials, "cap": cap,
                        "input_total": sum(item["amount"] for item in contributions),
                        "input_series": len({item["identity"] for item in contributions}),
                        "cohort_generations": partitions,
                        "observed_cells": len(observed)}
    plan = {"status": status, "manifest": manifest, "contract_version": contract["version"],
            "mapping_version": mapping["version"] if mapping else None, "evidence": evidence_summary}
    plan["basis"] = digest(dict(route), contract, mapping, observed, plan)
    return plan
