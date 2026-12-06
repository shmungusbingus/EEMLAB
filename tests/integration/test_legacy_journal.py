import json
import sqlite3
from pathlib import Path

from eemlab.storage.project import Project


def test_legacy_journal_is_preserved_and_catalog_is_backfilled(tmp_path):
    schema = Path(__file__).resolve().parents[1] / "fixtures" / "legacy_v2.sql"
    with sqlite3.connect(tmp_path / "project.sqlite3") as db:
        db.executescript(schema.read_text(encoding="utf-8"))
        db.execute("INSERT INTO preparations VALUES ('bottle')")
        db.execute("INSERT INTO samples VALUES (1, 'bottle', 'sample', 'PURE_STD', NULL)")
        db.execute(
            """INSERT INTO measurements
               (id, digest, filename, prep_code, sample_id, role, dilution, repeat_number, metadata, qc, processing)
               VALUES (1, 'digest', 'raw.csv', 'bottle', 1, 'PURE_STD', 2, 1, '{}', '{}', '{}')"""
        )
        manifest = {"substances": {"A": {"standards": [{"id": 1, "mg_l": 0.5}]}}}
        db.execute(
            """INSERT INTO calibration_models (id, name, digest, model, manifest, diagnostics, inputs)
               VALUES (1, 'old', 'model-checksum', X'01', ?, '{}', ?)""",
            (json.dumps(manifest), json.dumps([{"id": 1, "sample_id": 1}])),
        )
        result = json.dumps({"id": 1, "sample_id": 1, "roi": {"A": {"status": "detected", "mg_l": 0.5}}})
        db.execute(
            "INSERT INTO quantitative_runs (calibration_id, measurement_id, result) VALUES (1, 1, ?)", (result,)
        )

    project = Project(tmp_path)
    try:
        db = project.db
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT digest, model FROM calibration_models").fetchone()[:] == ("model-checksum", b"\x01")
        assert db.execute("SELECT result FROM quantitative_runs").fetchone()[0] == result
        assert db.execute("SELECT dilution_factor FROM samples").fetchone()[0] == 2
        assert db.execute("SELECT added_concentration FROM sample_ground_truth").fetchone()[0] == 0.5
        assert db.execute("SELECT mg_l FROM predictions WHERE method='roi'").fetchone()[0] == 0.5
    finally:
        project.close()
