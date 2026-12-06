from sqlite3 import Connection

from eemlab.storage.catalog import backfill_catalog

SCHEMA_VERSION = 4

TABLES = (
    """CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, real_date TEXT, operator TEXT
, name TEXT, instrument_mode_hash TEXT, blank_measurement_id INTEGER REFERENCES measurements(id), raman_area REAL, notes TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS preparations (
    code TEXT PRIMARY KEY
, origin_type TEXT, brand_name TEXT, notes TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS measurements (
    id INTEGER PRIMARY KEY,
    digest TEXT NOT NULL, filename TEXT NOT NULL,
    session_id TEXT REFERENCES sessions(id),
    prep_code TEXT REFERENCES preparations(code),
    role TEXT NOT NULL, dilution REAL NOT NULL, repeat_number INTEGER NOT NULL,
    blank_id INTEGER REFERENCES measurements(id),
    metadata TEXT NOT NULL, qc TEXT NOT NULL, processing TEXT NOT NULL, sample_id INTEGER REFERENCES samples(id), notes TEXT NOT NULL DEFAULT '', archived_at TEXT,
    UNIQUE (digest, filename, session_id, prep_code, role, repeat_number)
)""",
    """CREATE TABLE IF NOT EXISTS samples (
        id INTEGER PRIMARY KEY, prep_code TEXT NOT NULL REFERENCES preparations(code),
        code TEXT NOT NULL, role TEXT NOT NULL, base_id INTEGER REFERENCES samples(id), dilution_factor REAL CHECK (dilution_factor >= 1), is_blind_encoded INTEGER NOT NULL DEFAULT 0 CHECK (is_blind_encoded IN (0,1)), notes TEXT NOT NULL DEFAULT '',
        UNIQUE (prep_code, code)
    )""",
    """CREATE TABLE IF NOT EXISTS measurement_revisions (
        id INTEGER PRIMARY KEY, measurement_id INTEGER NOT NULL REFERENCES measurements(id),
        snapshot TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS calibration_models (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL, model BLOB NOT NULL,
        manifest TEXT NOT NULL, diagnostics TEXT NOT NULL, inputs TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, approved_at TEXT, approved_by TEXT
    , calculation_version TEXT)""",
    """CREATE TABLE IF NOT EXISTS quantitative_runs (
        id INTEGER PRIMARY KEY, calibration_id INTEGER NOT NULL REFERENCES calibration_models(id),
        measurement_id INTEGER NOT NULL REFERENCES measurements(id), result TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS blind_runs (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, calibration_id INTEGER NOT NULL REFERENCES calibration_models(id),
        digest TEXT NOT NULL, protocol TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS blind_scores (
        blind_id INTEGER PRIMARY KEY REFERENCES blind_runs(id), key TEXT NOT NULL, result TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS substances (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
        category TEXT, unit_default TEXT, peak_ex_hint REAL CHECK (peak_ex_hint > 0),
        peak_em_hint REAL CHECK (peak_em_hint > 0), notes TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS calibration_substances (
        calibration_id INTEGER NOT NULL REFERENCES calibration_models(id),
        substance_id INTEGER NOT NULL REFERENCES substances(id), model_name TEXT NOT NULL,
        PRIMARY KEY (calibration_id, model_name)
    )""",
    """CREATE TABLE IF NOT EXISTS sample_ground_truth (
        id INTEGER PRIMARY KEY, sample_id INTEGER NOT NULL REFERENCES samples(id),
        substance_id INTEGER NOT NULL REFERENCES substances(id),
        added_concentration REAL NOT NULL CHECK (added_concentration >= 0),
        unit TEXT NOT NULL, is_hidden_until_unlock INTEGER NOT NULL CHECK (is_hidden_until_unlock IN (0,1)),
        blind_run_id INTEGER REFERENCES blind_scores(blind_id),
        CHECK ((blind_run_id IS NULL AND is_hidden_until_unlock=0)
            OR (blind_run_id IS NOT NULL AND is_hidden_until_unlock=1))
    )""",
    """CREATE TABLE IF NOT EXISTS predictions (
        id INTEGER PRIMARY KEY, measurement_id INTEGER NOT NULL REFERENCES measurements(id),
        sample_id INTEGER REFERENCES samples(id),
        calibration_id INTEGER NOT NULL REFERENCES calibration_models(id),
        substance_id INTEGER NOT NULL REFERENCES substances(id),
        model_name TEXT NOT NULL,
        quantitative_run_id INTEGER REFERENCES quantitative_runs(id),
        blind_run_id INTEGER REFERENCES blind_runs(id), blind_code TEXT,
        method TEXT NOT NULL CHECK (method IN ('roi','nnls')), status TEXT NOT NULL,
        mg_l REAL, lod_mg_l REAL, interval_low_mg_l REAL, interval_high_mg_l REAL, refusal TEXT,
        CHECK ((quantitative_run_id IS NOT NULL AND blind_run_id IS NULL AND blind_code IS NULL)
            OR (quantitative_run_id IS NULL AND blind_run_id IS NOT NULL AND blind_code IS NOT NULL))
    )""",
    """CREATE TABLE IF NOT EXISTS project_processing (
        id INTEGER PRIMARY KEY CHECK(id=1), settings_json TEXT NOT NULL
    )""",
)

INDEXES_AND_VIEWS = (
    """CREATE INDEX IF NOT EXISTS by_digest ON measurements(digest)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS sample_scan_repeat ON measurements (sample_id, repeat_number)
       WHERE sample_id IS NOT NULL""",
    """CREATE INDEX IF NOT EXISTS active_blank_references ON measurements (blank_id) WHERE archived_at IS NULL""",
    """CREATE UNIQUE INDEX IF NOT EXISTS known_sample_substances ON sample_ground_truth (sample_id, substance_id)
       WHERE blind_run_id IS NULL""",
    """CREATE UNIQUE INDEX IF NOT EXISTS blind_sample_substances ON sample_ground_truth (sample_id, substance_id, blind_run_id)
       WHERE blind_run_id IS NOT NULL""",
    """CREATE UNIQUE INDEX IF NOT EXISTS quantitative_prediction_entry ON predictions
       (quantitative_run_id, method, model_name) WHERE quantitative_run_id IS NOT NULL""",
    """CREATE UNIQUE INDEX IF NOT EXISTS blind_prediction_entry ON predictions
       (blind_run_id, blind_code, method, model_name) WHERE blind_run_id IS NOT NULL""",
    """CREATE INDEX IF NOT EXISTS predictions_by_sample ON predictions (sample_id, substance_id)""",
    """CREATE VIEW IF NOT EXISTS measurement_passports AS
       SELECT id, sample_id, session_id, repeat_number, filename,
              'raw/' || digest || '.csv' AS raw_csv_path,
              'matrices/' || json_extract(processing, '$.matrix') AS tensor_npz_path,
              metadata AS params_json, json_extract(qc, '$.status') AS qc_status,
              json_extract(qc, '$.messages') AS qc_messages_json,
              json_extract(processing, '$.version') AS calculation_version, archived_at
       FROM measurements""",
)

LEGACY_COLUMNS = {
    "measurements": (
        "sample_id INTEGER REFERENCES samples(id)",
        "notes TEXT NOT NULL DEFAULT ''",
        "archived_at TEXT",
    ),
    "sessions": (
        "name TEXT",
        "instrument_mode_hash TEXT",
        "blank_measurement_id INTEGER REFERENCES measurements(id)",
        "raman_area REAL",
        "notes TEXT NOT NULL DEFAULT ''",
    ),
    "preparations": (
        "origin_type TEXT",
        "brand_name TEXT",
        "notes TEXT NOT NULL DEFAULT ''",
    ),
    "samples": (
        "dilution_factor REAL CHECK (dilution_factor >= 1)",
        "is_blind_encoded INTEGER NOT NULL DEFAULT 0 CHECK (is_blind_encoded IN (0,1))",
        "notes TEXT NOT NULL DEFAULT ''",
    ),
    "calibration_models": ("calculation_version TEXT",),
}


def initialize_schema(db: Connection) -> None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise ValueError(f"Формат проекта версии {version} не поддерживается")
        if version == SCHEMA_VERSION:
            return

        existing = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='measurements'").fetchone()
        for statement in TABLES:
            db.execute(statement)
        if existing:
            upgrade_legacy_project(db, version)
        for statement in INDEXES_AND_VIEWS:
            db.execute(statement)
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def upgrade_legacy_project(db: Connection, previous_version: int) -> None:
    for table, declarations in LEGACY_COLUMNS.items():
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for declaration in declarations:
            if declaration.split(maxsplit=1)[0] not in columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {declaration}")

    if previous_version < 3:
        db.execute("UPDATE samples SET is_blind_encoded=1 WHERE role='BLIND_TEST'")
        backfill_catalog(db)
    db.execute("""UPDATE samples SET dilution_factor=(
        SELECT MIN(m.dilution) FROM measurements m WHERE m.sample_id=samples.id
        HAVING COUNT(*) > 0 AND MIN(m.dilution)=MAX(m.dilution)
    ) WHERE EXISTS (SELECT 1 FROM measurements m WHERE m.sample_id=samples.id)""")
