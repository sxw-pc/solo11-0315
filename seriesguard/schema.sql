CREATE TABLE command_journal (
    seq INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    raw TEXT NOT NULL,
    result TEXT NOT NULL,
    seal TEXT NOT NULL
);
CREATE TABLE datasets (
    name TEXT PRIMARY KEY,
    dimensions TEXT NOT NULL,
    window_size INTEGER NOT NULL CHECK(window_size > 0)
);
CREATE TABLE collectors (
    dataset TEXT NOT NULL REFERENCES datasets(name),
    partition TEXT NOT NULL,
    operator TEXT NOT NULL,
    PRIMARY KEY(dataset, partition)
);
CREATE TABLE cohort_windows (
    dataset TEXT NOT NULL,
    partition TEXT NOT NULL,
    window INTEGER NOT NULL,
    generation INTEGER NOT NULL CHECK(generation > 0),
    sealed INTEGER NOT NULL CHECK(sealed IN (0,1)),
    PRIMARY KEY(dataset, partition, window),
    FOREIGN KEY(dataset,partition) REFERENCES collectors(dataset,partition)
);
CREATE TABLE contributions (
    dataset TEXT NOT NULL,
    partition TEXT NOT NULL,
    window INTEGER NOT NULL,
    identity TEXT NOT NULL,
    revision INTEGER NOT NULL,
    amount INTEGER,
    PRIMARY KEY(dataset, partition, window, identity),
    FOREIGN KEY(dataset,partition,window) REFERENCES cohort_windows(dataset,partition,window)
);
CREATE TABLE contribution_edits (
    dataset TEXT NOT NULL,
    partition TEXT NOT NULL,
    window INTEGER NOT NULL,
    identity TEXT NOT NULL,
    revision INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    amount INTEGER,
    PRIMARY KEY(dataset,partition,window,identity,revision),
    FOREIGN KEY(dataset,partition,window,identity) REFERENCES contributions(dataset,partition,window,identity)
);
CREATE TABLE contract_authorities (
    dataset TEXT NOT NULL REFERENCES datasets(name),
    owner TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('label-admin','export-admin')),
    PRIMARY KEY(dataset, role),
    UNIQUE(dataset,owner)
);
CREATE TABLE label_contracts (
    dataset TEXT NOT NULL REFERENCES datasets(name),
    version INTEGER NOT NULL,
    start_window INTEGER NOT NULL,
    cap INTEGER NOT NULL CHECK(cap > 0),
    tiers TEXT NOT NULL,
    protected TEXT NOT NULL,
    PRIMARY KEY(dataset,version),
    UNIQUE(dataset,start_window)
);
CREATE TABLE label_mappings (
    dataset TEXT NOT NULL,
    contract_version INTEGER NOT NULL,
    version INTEGER NOT NULL,
    starts INTEGER NOT NULL,
    expires INTEGER NOT NULL CHECK(expires > starts),
    aliases TEXT NOT NULL,
    fault_at INTEGER,
    PRIMARY KEY(dataset,contract_version,version),
    FOREIGN KEY(dataset,contract_version) REFERENCES label_contracts(dataset,version)
);
CREATE TABLE mapping_events (
    dataset TEXT NOT NULL,
    contract_version INTEGER NOT NULL,
    mapping_version INTEGER NOT NULL,
    at INTEGER NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY(dataset,contract_version,mapping_version),
    FOREIGN KEY(dataset,contract_version,mapping_version)
        REFERENCES label_mappings(dataset,contract_version,version)
);
CREATE TABLE export_routes (
    name TEXT PRIMARY KEY,
    dataset TEXT NOT NULL REFERENCES datasets(name),
    owner TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('exact','adaptive')),
    cap INTEGER NOT NULL CHECK(cap > 0),
    UNIQUE(dataset,owner)
);
CREATE TABLE export_heads (
    route TEXT NOT NULL REFERENCES export_routes(name),
    window INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    checked_at INTEGER NOT NULL,
    status TEXT NOT NULL,
    PRIMARY KEY(route,window)
);
CREATE TABLE export_plans (
    route TEXT NOT NULL REFERENCES export_routes(name),
    window INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    basis TEXT NOT NULL,
    checked_at INTEGER NOT NULL,
    contract_version INTEGER NOT NULL,
    mapping_version INTEGER,
    evidence TEXT NOT NULL,
    status TEXT NOT NULL,
    manifest TEXT NOT NULL,
    PRIMARY KEY(route,window,revision)
);
CREATE TABLE export_inventory (
    route TEXT NOT NULL,
    window INTEGER NOT NULL,
    identity TEXT NOT NULL,
    amount INTEGER NOT NULL,
    PRIMARY KEY(route,window,identity),
    FOREIGN KEY(route,window) REFERENCES export_heads(route,window)
);
CREATE TABLE export_receipts (
    route TEXT NOT NULL,
    window INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    predecessor INTEGER NOT NULL,
    removed TEXT NOT NULL,
    upserts TEXT NOT NULL,
    retained INTEGER NOT NULL,
    PRIMARY KEY(route,window,revision),
    FOREIGN KEY(route,window,revision) REFERENCES export_plans(route,window,revision)
);
