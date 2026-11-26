# 遥测标签基数治理台 · Series Guard

An offline middleware workbench for operating a bounded telemetry-series export. It consumes additive counts that collectors have already assigned to aligned windows. Series exported for a window form a partition of those observations. The policy chooses which dimensions remain visible in the exported identity.

## Run

    python -B -m seriesguard --db demo.sqlite demo
    python -B -m seriesguard --db demo.sqlite state export_inventory
    python -B -m seriesguard --db demo.sqlite audit --rebuild reproduced.sqlite
    python -B -m unittest discover -s tests -v

Python 3.11+ and its SQLite module suffice. Run from the source checkout. The demo needs an empty database on its first run and can be retried with the same database. Each mutating command accepts a deterministic caller-supplied ID. Reusing an ID with another input exits 2. A recorded business refusal exits 2 when invoked directly and is expected by fixture-based demos. The local actor identifiers stand for pre-authorized roles in this offline model.

## Independently operated subsystems

| Entry | Independent decisions | Durable entities |
| --- | --- | --- |
| cohort | Enroll a disjoint partition, fence late updates, seal/reopen a window, withdraw/replace a cell | datasets, collectors, cohort_windows, contributions, contribution_edits |
| contract | Bind authorities, select a window-effective version, accept nested projections, activate/fault an alias mapping | contract_authorities, label_contracts, label_mappings, mapping_events |
| export | Bind the local consumer scope, choose a feasible grouping, reject a stale plan, replace inventory under predecessor CAS | export_routes, export_plans, export_heads, export_inventory, export_receipts |

Each entry exposes operation help. Pass a single JSON object using --json or a UTF-8 file using --file. A dataset can be used for collector intake before any contract exists. Contract policies may be prepared before observations arrive. Exports retain separate state for each route and window, including pending and prohibited outcomes. The JSONL fixtures give every accepted argument and expected decision. Apply a custom scenario via apply FILE.

## Identity and accounting

Collectors represent disjoint source partitions. A full label tuple is one cell per window and partition. Revisions replace that cell in place while retaining its history. Null withdraws the cell. A zero stays in the cardinality budget. The same tuple reported by different partitions belongs to one series identity with their sum. Partition enrollment freezes when the dataset first acquires a window, so a closed window has a stable expected roster.

The window starts at an integer multiple of its configured width. The export observation clock must reach the exclusive end and every partition must seal its current generation. Reopening advances the generation and authorizes specific corrections. A re-export can withdraw an invalidated inventory while waiting for resealing. It later replaces that inventory with the corrected totals.

An exact identity contains the full tuple. An adaptive route can try configured groupings in descending granularity. Every grouping is a strict subset of its predecessor. Protected selectors preserve their matching full tuples at every tier. The other tuples go to exactly one group. Each projected value carries a raw or bucket tag, so a source label matching a bucket name stays separate. The allocator exports all represented observations or reports a blocked plan with zero published series. A plan records each attempted grouping's count and the source total for operator review.

A contract is selected by the original window start. A mapping version is selected by the export observation clock. Its expiry and fault boundary are exclusive. A newer mapping permanently supersedes older mappings for the clock region it claimed. Expired or faulted replacements therefore fall back to literal labels. Tight budgets can force a temporary withdrawal even though the original observations are unchanged.

## Corrections and replay

Preparation binds the selected policy, mappings, contributor revisions and seals to an evidence digest. Apply rechecks the digest at the proposed clock, pins the predecessor revision, and checks that stored inventory still matches the predecessor manifest. It writes removals, upserts, head revision, and receipt in one transaction. Same-revision confirmation can return the original receipt after later changes. An exact route and an adaptive route with independent actors can legally reach different inventories from the same closed inputs.

| Fixture | Disruption | Recovery |
| --- | --- | --- |
| demo | An alias expires between plan and apply, and an exact route exceeds cap | Live adaptive inventory is withdrawn, then reissued under a replacement mapping |
| mapping-fault | Fault invalidates a prepared manifest | Fresh blocked decision retracts old identities, then a new mapping restores totals |
| cohort-reopen | A sealed source needs correction and a stale producer retries | The new generation accepts the edit, seals, and restores the corrected aggregate |

The audit re-executes stored inputs in a blank database and compares each rebuilt decision with its original result. It compares every actual business table with the rebuilt tables under one read snapshot. The journal seal detects edits to stored command or result bytes. The seal is local integrity evidence. A verified replay can be saved to a new database path, after which its state is also inspectable through the CLI. On mismatch the command exits 2 with a JSON report containing the affected command or table and example missing rows.

This source models additive pre-aggregated cells with integer counts, static partition rosters, and local atomic publication. Window reconstruction, linked exception frames, network exporters, sketches, and remote authentication are outside its operating boundary.
