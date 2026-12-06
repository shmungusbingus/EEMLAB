from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from sqlite3 import Row
from typing import Annotated, Literal

from pydantic import Field
from pydantic.dataclasses import dataclass

from eemlab.core.constants import ADVISORY_VERSION
from eemlab.core.schemas import ProcessingSettings
from eemlab.io.cary import parse_bytes
from eemlab.preprocessing import prepare_matrix, preprocess
from eemlab.qc import inspect
from eemlab.storage.backup import backup_project
from eemlab.storage.database import open_database, stored_id
from eemlab.storage.matrix_store import MatrixStore
from eemlab.storage.measurements import MeasurementRepository

ROLES = {"EXTERNAL_WATER", "BLANK", "PURE_STD", "LAB_MIX", "BLIND_TEST"}


@dataclass(frozen=True)
class Sample:
    session: str | None = None
    real_date: str | None = None
    preparation: str | None = None
    role: Literal["EXTERNAL_WATER", "BLANK", "PURE_STD", "LAB_MIX", "BLIND_TEST"] = "EXTERNAL_WATER"
    dilution: Annotated[float, Field(ge=1, allow_inf_nan=False)] = 1.0
    repeat: Annotated[int, Field(ge=1)] = 1
    code: str | None = None
    base_code: str | None = None
    notes: str = ""


class Project:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.files = MatrixStore(path)
        self.raw_dir = self.files.raw_dir
        self.matrix_dir = self.files.matrix_dir
        self.db = open_database(path / "project.sqlite3")
        self.measurements = MeasurementRepository(self.db)

    def close(self):
        self.db.close()

    def records(self, *, archived: bool = False) -> list[Row]:
        return self.measurements.records(archived=archived)

    def get(self, record_id: int, *, active_only: bool = False) -> Row:
        return self.measurements.get(record_id, active_only=active_only)

    def archive_measurements(self, identifiers):
        return self.measurements.archive_measurements(identifiers)

    def restore_measurements(self, identifiers):
        return self.measurements.restore_measurements(identifiers)

    def load_raw(self, row):
        return self.files.load_raw(row)

    def load_processed(self, row):
        return self.files.load_processed(row)

    def processing_settings(self):
        row = self.db.execute("SELECT settings_json FROM project_processing WHERE id=1").fetchone()
        return ProcessingSettings.model_validate_json(row[0]) if row else ProcessingSettings()

    def save_processing_settings(self, settings):
        settings = ProcessingSettings.model_validate(settings)
        with self.db:
            self.db.execute(
                """INSERT INTO project_processing VALUES (1, ?)
                ON CONFLICT(id) DO UPDATE SET settings_json=excluded.settings_json""",
                (settings.model_dump_json(),),
            )

    def _sample_id(self, sample: Sample, *, editing=0) -> int | None:
        if sample.real_date:
            date.fromisoformat(sample.real_date)
            if not sample.session:
                raise ValueError("Для даты укажите рабочую серию")
        if sample.session:
            self.db.execute(
                "INSERT OR IGNORE INTO sessions (id, real_date) VALUES (?, ?)", (sample.session, sample.real_date)
            )
            stored = self.db.execute("SELECT real_date FROM sessions WHERE id=?", (sample.session,)).fetchone()[0]
            if sample.real_date and stored and stored != sample.real_date:
                raise ValueError("Для этой серии уже указана другая дата")
            if sample.real_date and stored is None:
                self.db.execute("UPDATE sessions SET real_date=? WHERE id=?", (sample.real_date, sample.session))
        if sample.preparation:
            self.db.execute("INSERT OR IGNORE INTO preparations (code) VALUES (?)", (sample.preparation,))
        if not sample.code:
            if sample.base_code:
                raise ValueError("Для привязки исходной пробы укажите код текущей пробы")
            return None
        if not sample.preparation:
            raise ValueError("Для кода пробы укажите код бутылки или приготовления")
        row = self.db.execute(
            "SELECT * FROM samples WHERE prep_code=? AND code=?", (sample.preparation, sample.code)
        ).fetchone()
        base_id = row["base_id"] if row is not None else None
        if row is not None and row["role"] != sample.role:
            raise ValueError("У пробы с таким кодом уже другая роль")
        if sample.base_code:
            base = self.db.execute(
                "SELECT * FROM samples WHERE prep_code=? AND code=?", (sample.preparation, sample.base_code)
            ).fetchone()
            if base is None or sample.base_code == sample.code or base["base_id"] is not None:
                raise ValueError("Укажите отдельную исходную пробу этой же бутылки без собственной пары")
            if base_id is not None and base_id != base["id"]:
                raise ValueError("У этой пробы уже указана другая исходная проба")
            if row is not None and self.db.execute("SELECT 1 FROM samples WHERE base_id=?", (row["id"],)).fetchone():
                raise ValueError("Эта проба уже указана как исходная для другой пробы")
            base_id = base["id"]
        if row is None:
            return self.db.execute(
                """INSERT INTO samples (prep_code, code, role, base_id, dilution_factor, is_blind_encoded)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    sample.preparation,
                    sample.code,
                    sample.role,
                    base_id,
                    sample.dilution,
                    int(sample.role == "BLIND_TEST"),
                ),
            ).lastrowid
        conflict = self.db.execute(
            "SELECT repeat_number, dilution FROM measurements WHERE sample_id=? AND id<>? AND dilution<>? LIMIT 1",
            (row["id"], editing, sample.dilution),
        ).fetchone()
        if conflict is not None:
            raise ValueError(
                f"Для пробы «{sample.code}» повтор № {conflict['repeat_number']} имеет разбавление "
                f"{conflict['dilution']:g}. Для другого разбавления укажите отдельный код пробы."
            )
        self.db.execute(
            "UPDATE samples SET base_id=?, dilution_factor=? WHERE id=?", (base_id, sample.dilution, row["id"])
        )
        return row["id"]

    def assert_dilution(self, row):
        if row["sample_id"] is None:
            return
        recorded = self.db.execute("SELECT dilution_factor FROM samples WHERE id=?", (row["sample_id"],)).fetchone()
        if recorded is None or recorded["dilution_factor"] != row["dilution"]:
            raise ValueError(f"Замер № {row['id']}: согласуйте разбавление с карточкой пробы и её повторами")

    def sample_info(self, row):
        real_date = None
        if row["session_id"]:
            real_date = self.db.execute("SELECT real_date FROM sessions WHERE id=?", (row["session_id"],)).fetchone()[
                0
            ]
        record = self.db.execute(
            """
            SELECT samples.code, base.code AS base_code
            FROM samples LEFT JOIN samples AS base ON base.id=samples.base_id
            WHERE samples.id=?
        """,
            (row["sample_id"],),
        ).fetchone()
        return Sample(
            row["session_id"],
            real_date,
            row["prep_code"],
            row["role"],
            row["dilution"],
            row["repeat_number"],
            record["code"] if record else None,
            record["base_code"] if record else None,
            row["notes"],
        )

    def _process(self, raw, digest, sample, blank_id, absorption_digest, settings):
        qc = inspect(raw)
        blank = self.get(blank_id, active_only=True) if blank_id is not None else None
        if blank is not None and (
            blank["role"] != "BLANK" or digest == blank["digest"] or json.loads(blank["qc"])["status"] == "REJECT"
        ):
            raise ValueError("Нужен отдельный замер, отмеченный как пригодный бланк")
        absorption = self.files.absorbance(absorption_digest)
        matrix = preprocess(
            raw,
            blank=self.load_raw(blank) if blank else None,
            session=sample.session,
            blank_session=blank["session_id"] if blank else None,
            dilution=sample.dilution,
            absorbance=absorption,
        )
        matrix = prepare_matrix(matrix, settings)
        if not matrix.valid.any() and qc.status.name != "REJECT":
            raise ValueError("Рабочая сетка не пересекается с валидной областью исходного замера")
        settings_data = settings.model_dump(mode="json")
        inputs = [digest, blank["digest"] if blank else None, sample.dilution, ADVISORY_VERSION, settings_data]
        if absorption_digest is not None:
            inputs.append(absorption_digest)
        matrix_name = hashlib.sha256(json.dumps(inputs).encode()).hexdigest() + ".npz"
        self.files.archive_matrix(matrix_name, matrix)
        quality = {**asdict(qc), "status": qc.status.name}

        processing_warnings = matrix.messages[1:] if blank is None else matrix.messages
        if processing_warnings:
            quality["messages"] = (*qc.messages, *processing_warnings)
            if quality["status"] == "OK":
                quality["status"] = "WARN"
        processing = {
            "matrix": matrix_name,
            "version": ADVISORY_VERSION,
            "unit": matrix.unit,
            "raman_area": matrix.raman_area,
            "messages": matrix.messages,
            "absorbance_digest": absorption_digest,
            "settings": settings_data,
        }
        return json.dumps(quality, ensure_ascii=False), json.dumps(processing, ensure_ascii=False)

    def import_csv(
        self,
        path: Path,
        sample: Sample = Sample(),
        *,
        blank_id: int | None = None,
        absorbance_path: Path | None = None,
    ):
        identifier, _ = self.import_csv_with_status(
            path,
            sample,
            blank_id=blank_id,
            absorbance_path=absorbance_path,
        )
        return identifier

    def import_csv_with_status(
        self,
        path: Path,
        sample: Sample = Sample(),
        *,
        blank_id: int | None = None,
        absorbance_path: Path | None = None,
    ) -> tuple[int, bool]:
        supplied = path.read_bytes()
        raw = parse_bytes(supplied, path.name)
        digest = hashlib.sha256(supplied).hexdigest()
        self.files.archive_csv(digest, supplied)
        absorption_digest = self.files.archive_absorbance(absorbance_path)
        meta = {
            **asdict(raw.instrument),
            "mode": raw.instrument.mode,
            "layout": raw.layout,
            "encoding": raw.encoding,
            "em_range": raw.em_range,
            "ex_range": [float(raw.excitation.min()), float(raw.excitation.max())],
            "origin": str(path.resolve()),
        }
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            sample_id = self._sample_id(sample)
            identity = (digest, path.name, sample.session, sample.preparation, sample.role, sample.repeat)
            existing = self.db.execute(
                """SELECT * FROM measurements
                   WHERE digest=? AND filename=? AND session_id IS ? AND prep_code IS ?
                         AND role=? AND repeat_number=?""",
                identity,
            ).fetchone()
            if existing is not None:
                if existing["archived_at"] is not None:
                    raise ValueError(f"Замер № {existing['id']} уже в архиве. Восстановите его в меню «Проект».")
                if (
                    existing["dilution"] != sample.dilution
                    or existing["blank_id"] != blank_id
                    or existing["sample_id"] != sample_id
                    or existing["notes"] != sample.notes
                    or json.loads(existing["processing"]).get("absorbance_digest") != absorption_digest
                ):
                    raise ValueError("Этот замер уже существует. Измените его в журнале замеров.")
                return existing["id"], False
            self._check_repeat(sample_id, sample.repeat)
            quality, processing = self._process(
                raw, digest, sample, blank_id, absorption_digest, self.processing_settings()
            )
            cursor = self.db.execute(
                """INSERT INTO measurements
                   (digest, filename, session_id, prep_code, role, repeat_number, dilution,
                    blank_id, metadata, qc, processing, sample_id, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    *identity,
                    sample.dilution,
                    blank_id,
                    json.dumps(meta, ensure_ascii=False),
                    quality,
                    processing,
                    sample_id,
                    sample.notes,
                ),
            )
            return stored_id(cursor), True

    def _check_repeat(self, sample_id, repeat, measurement_id=0):
        if (
            sample_id is not None
            and self.db.execute(
                "SELECT 1 FROM measurements WHERE sample_id=? AND repeat_number=? AND id<>?",
                (sample_id, repeat, measurement_id),
            ).fetchone()
        ):
            raise ValueError("Для этой пробы уже существует замер с таким номером повтора")

    def update_measurement(
        self, identifier, sample, *, blank_id=None, absorbance_path=None, apply_current_processing=False
    ):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.get(identifier, active_only=True)
            previous_sample = self.sample_info(row)
            if row["role"] == "BLANK" and (sample.role != "BLANK" or row["session_id"] != sample.session):
                if self.db.execute("SELECT 1 FROM measurements WHERE blank_id=?", (identifier,)).fetchone():
                    raise ValueError("Замер используется как бланк. Сначала переназначьте бланки зависимых замеров.")
            if row["role"] == "BLANK" and (sample.role != "BLANK" or row["session_id"] != sample.session):
                self.db.execute(
                    """UPDATE sessions SET blank_measurement_id=NULL, instrument_mode_hash=NULL, raman_area=NULL
                                   WHERE blank_measurement_id=?""",
                    (identifier,),
                )
            sample_id = self._sample_id(sample, editing=identifier)
            if (
                sample_id is not None
                and sample_id == row["sample_id"]
                and previous_sample.base_code
                and not sample.base_code
            ):
                self.db.execute("UPDATE samples SET base_id=NULL WHERE id=?", (sample_id,))
            self._check_repeat(sample_id, sample.repeat, identifier)
            if self.db.execute(
                """SELECT 1 FROM measurements WHERE digest=? AND filename=? AND session_id IS ?
                   AND prep_code IS ? AND role=? AND repeat_number=? AND id<>?""",
                (
                    row["digest"],
                    row["filename"],
                    sample.session,
                    sample.preparation,
                    sample.role,
                    sample.repeat,
                    identifier,
                ),
            ).fetchone():
                raise ValueError("Такой замер уже существует")
            absorption_digest = (
                self.files.archive_absorbance(absorbance_path)
                if absorbance_path
                else json.loads(row["processing"]).get("absorbance_digest")
            )
            settings = (
                self.processing_settings()
                if apply_current_processing
                else ProcessingSettings.model_validate(json.loads(row["processing"]).get("settings", {}))
            )
            qc, processing = self._process(
                self.load_raw(row), row["digest"], sample, blank_id, absorption_digest, settings
            )
            self.db.execute(
                "INSERT INTO measurement_revisions (measurement_id, snapshot) VALUES (?, ?)",
                (
                    identifier,
                    json.dumps({"measurement": dict(row), "sample": asdict(previous_sample)}, ensure_ascii=False),
                ),
            )
            self.db.execute(
                """UPDATE measurements SET session_id=?, prep_code=?, role=?, dilution=?, repeat_number=?,
                   blank_id=?, qc=?, processing=?, sample_id=?, notes=? WHERE id=?""",
                (
                    sample.session,
                    sample.preparation,
                    sample.role,
                    sample.dilution,
                    sample.repeat,
                    blank_id,
                    qc,
                    processing,
                    sample_id,
                    sample.notes,
                    identifier,
                ),
            )
            if row["sample_id"] is not None and row["sample_id"] != sample_id:
                self.db.execute(
                    """UPDATE samples SET dilution_factor=(
                    SELECT MIN(dilution) FROM measurements WHERE sample_id=?
                    HAVING COUNT(*) > 0 AND MIN(dilution)=MAX(dilution)
                ) WHERE id=?""",
                    (row["sample_id"], row["sample_id"]),
                )

    def backup(self, destination: Path) -> None:
        backup_project(self.db, self.files, destination)

    def import_folder(self, folder: Path, sample: Sample = Sample(), *, blank_id: int | None = None):
        imported, errors = [], []
        files = sorted(path for path in folder.rglob("*") if path.is_file() and path.suffix.casefold() == ".csv")
        for index, path in enumerate(files):
            try:
                options = replace(sample, repeat=sample.repeat + index) if sample.code else sample
                imported.append(self.import_csv(path, options, blank_id=blank_id))
            except (ValueError, OSError) as exc:
                errors.append((path, str(exc)))
        return imported, errors
