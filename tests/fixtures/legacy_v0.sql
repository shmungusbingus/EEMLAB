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
