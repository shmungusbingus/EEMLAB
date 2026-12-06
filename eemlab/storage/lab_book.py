from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from sqlite3 import Connection, Row

from eemlab.storage.catalog import (
    ensure_substance,
    model_substances,
    record_predictions,
    record_revealed_doses,
    record_standard,
)
from eemlab.storage.database import stored_id


class LabBook:
    def __init__(self, db: Connection) -> None:
        self.db = db

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def calibrations(self, *, approved_only: bool = False) -> list[Row]:
        return list(
            self.db.execute(
                """SELECT id, name, created_at, diagnostics, approved_at, approved_by
               FROM calibration_models WHERE (?=0 OR approved_at IS NOT NULL) ORDER BY id DESC""",
                (int(approved_only),),
            )
        )

    def calibration(self, identifier: int) -> Row | None:
        return self.db.execute("SELECT * FROM calibration_models WHERE id=?", (identifier,)).fetchone()

    def insert_calibration(
        self, name: str, digest: str, binary: bytes, manifest: str, diagnostics: str, inputs: str, version: str
    ) -> int:
        return stored_id(
            self.db.execute(
                """INSERT INTO calibration_models (name, digest, model, manifest, diagnostics, inputs, calculation_version)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (name, digest, binary, manifest, diagnostics, inputs, version),
            )
        )

    def add_standards(self, calibration: int, name: str, standards: list[tuple[int | None, float]]) -> None:
        substance = ensure_substance(self.db, name)
        self.db.execute("INSERT INTO calibration_substances VALUES (?, ?, ?)", (calibration, substance, name))
        for sample, dose in standards:
            record_standard(self.db, sample, substance, dose)

    def approve(self, identifier: int, author: str) -> None:
        self.db.execute(
            """UPDATE calibration_models SET approved_at=CURRENT_TIMESTAMP, approved_by=?
                           WHERE id=?""",
            (author, identifier),
        )

    def approved_by_digest(self, digest: str) -> Row | None:
        return self.db.execute(
            """SELECT id FROM calibration_models
            WHERE digest=? AND approved_at IS NOT NULL ORDER BY id DESC LIMIT 1""",
            (digest,),
        ).fetchone()

    def insert_prediction(self, calibration: int, measurement: int, payload: str, result: dict) -> int:
        identifier = stored_id(
            self.db.execute(
                "INSERT INTO quantitative_runs (calibration_id, measurement_id, result) VALUES (?, ?, ?)",
                (calibration, measurement, payload),
            )
        )
        record_predictions(self.db, calibration, model_substances(self.db, calibration), result, run_id=identifier)
        return identifier

    def predictions(self) -> list[Row]:
        return list(self.db.execute("SELECT * FROM quantitative_runs ORDER BY id DESC"))

    def insert_frozen(self, name: str, calibration: int, digest: str, canonical: str, predictions: dict) -> int:
        identifier = stored_id(
            self.db.execute(
                "INSERT INTO blind_runs (name, calibration_id, digest, protocol) VALUES (?, ?, ?, ?)",
                (name, calibration, digest, canonical),
            )
        )
        substances = model_substances(self.db, calibration)
        for code, result in predictions.items():
            record_predictions(self.db, calibration, substances, result, blind_id=identifier, code=code)
        return identifier

    def frozen_ids_by_digest(self, digest: str) -> list[int]:
        return [row["id"] for row in self.db.execute("SELECT id FROM blind_runs WHERE digest=? LIMIT 2", (digest,))]

    def blind_runs(self) -> list[Row]:
        return list(
            self.db.execute(
                """SELECT blind_runs.*, blind_scores.result, blind_scores.created_at AS scored_at
               FROM blind_runs LEFT JOIN blind_scores ON blind_scores.blind_id=blind_runs.id
               ORDER BY blind_runs.id DESC"""
            )
        )

    def blind_run(self, identifier: int) -> Row | None:
        return self.db.execute("SELECT * FROM blind_runs WHERE id=?", (identifier,)).fetchone()

    def is_scored(self, identifier: int) -> bool:
        return self.db.execute("SELECT 1 FROM blind_scores WHERE blind_id=?", (identifier,)).fetchone() is not None

    def insert_score(
        self, identifier: int, calibration: int, key_json: str, result_json: str, frozen: dict, key: dict
    ) -> None:
        self.db.execute(
            "INSERT INTO blind_scores (blind_id, key, result) VALUES (?, ?, ?)", (identifier, key_json, result_json)
        )
        record_revealed_doses(self.db, identifier, model_substances(self.db, calibration), frozen, key)
