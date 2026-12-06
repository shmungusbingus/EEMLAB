CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, real_date TEXT, operator TEXT
);
CREATE TABLE IF NOT EXISTS preparations (
    code TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS measurements (
    id INTEGER PRIMARY KEY,
    digest TEXT NOT NULL, filename TEXT NOT NULL,
    session_id TEXT REFERENCES sessions(id),
    prep_code TEXT REFERENCES preparations(code),
    role TEXT NOT NULL, dilution REAL NOT NULL, repeat_number INTEGER NOT NULL,
    blank_id INTEGER REFERENCES measurements(id),
    metadata TEXT NOT NULL, qc TEXT NOT NULL, processing TEXT NOT NULL,
    UNIQUE (digest, filename, session_id, prep_code, role, repeat_number)
);
CREATE INDEX IF NOT EXISTS by_digest ON measurements(digest);
CREATE TABLE samples (
        id INTEGER PRIMARY KEY, prep_code TEXT NOT NULL REFERENCES preparations(code),
        code TEXT NOT NULL, role TEXT NOT NULL, base_id INTEGER REFERENCES samples(id),
        UNIQUE (prep_code, code)
    );
ALTER TABLE measurements ADD COLUMN sample_id INTEGER REFERENCES samples(id);
ALTER TABLE measurements ADD COLUMN notes TEXT NOT NULL DEFAULT '';
CREATE UNIQUE INDEX sample_scan_repeat ON measurements (sample_id, repeat_number)
       WHERE sample_id IS NOT NULL;
CREATE TABLE measurement_revisions (
        id INTEGER PRIMARY KEY, measurement_id INTEGER NOT NULL REFERENCES measurements(id),
        snapshot TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
CREATE TABLE calibration_models (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL, model BLOB NOT NULL,
        manifest TEXT NOT NULL, diagnostics TEXT NOT NULL, inputs TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, approved_at TEXT, approved_by TEXT
    );
CREATE TABLE quantitative_runs (
        id INTEGER PRIMARY KEY, calibration_id INTEGER NOT NULL REFERENCES calibration_models(id),
        measurement_id INTEGER NOT NULL REFERENCES measurements(id), result TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
CREATE TABLE blind_runs (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, calibration_id INTEGER NOT NULL REFERENCES calibration_models(id),
        digest TEXT NOT NULL, protocol TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
CREATE TABLE blind_scores (
        blind_id INTEGER PRIMARY KEY REFERENCES blind_runs(id), key TEXT NOT NULL, result TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
ALTER TABLE measurements ADD COLUMN archived_at TEXT;
CREATE INDEX active_blank_references ON measurements (blank_id) WHERE archived_at IS NULL;
PRAGMA user_version=2;
