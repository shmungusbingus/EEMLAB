from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from sqlite3 import Row
from uuid import uuid4

from eemlab.chemometrics.quantitative import Calibration
from eemlab.core.constants import ADVISORY_VERSION
from eemlab.core.identifiers import name_key
from eemlab.core.schemas import BlindKey, CalibrationManifest
from eemlab.services import calculation
from eemlab.services.results import AnalysisRun, RecoveryResult
from eemlab.storage.lab_book import LabBook
from eemlab.storage.project import Project


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


class Laboratory:
    def __init__(self, project: Project) -> None:
        self.project = project
        self.book = LabBook(project.db)

    def calibrations(self, *, approved_only: bool = False) -> list[Row]:
        return self.book.calibrations(approved_only=approved_only)

    def calibration(self, identifier: int) -> Row:
        row = self.book.calibration(identifier)
        if row is None:
            raise ValueError(f"Калибровка № {identifier} отсутствует")
        return row

    def save_calibration(self, name: str, definition: object) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Укажите название калибровки")
        definition = CalibrationManifest.model_validate(definition).model_dump(mode="json")
        with self.book.transaction():
            model, diagnostics = calculation.build(self.project, definition)
            blank_ids = definition["blank_controls"]
            ids = [
                *blank_ids,
                *(entry["id"] for series in definition["substances"].values() for entry in series["standards"]),
            ]
            records = [self.project.get(int(identifier)) for identifier in ids]
            inputs = [
                {
                    "id": row["id"],
                    "filename": row["filename"],
                    "digest": row["digest"],
                    "blank_id": row["blank_id"],
                    "session_id": row["session_id"],
                    "preparation": row["prep_code"],
                    "sample_id": row["sample_id"],
                    "repeat": row["repeat_number"],
                    "dilution": row["dilution"],
                    "blank_digest": self.project.get(row["blank_id"])["digest"] if row["blank_id"] else None,
                    "processing": json.loads(row["processing"]),
                    "qc": json.loads(row["qc"]),
                }
                for row in records
            ]
            controls = [entry["preparation"] for entry in inputs[: len(blank_ids)]]
            issues = list(diagnostics["warnings"])
            if not all(controls) or len(set(controls)) < 3:
                issues.append("Не подтверждены три независимых приготовления контрольных бланков")
            diagnostics["approval_issues"] = issues
            out = io.BytesIO()
            model.write(out)
            binary = out.getvalue()
            identifier = self.book.insert_calibration(
                name,
                hashlib.sha256(binary).hexdigest(),
                binary,
                _json(definition),
                _json(diagnostics),
                _json(inputs),
                ADVISORY_VERSION,
            )
            for substance, series in definition["substances"].items():
                standards = [
                    (self.project.get(entry["id"])["sample_id"], entry["mg_l"]) for entry in series["standards"]
                ]
                self.book.add_standards(identifier, substance, standards)
        return identifier

    def approve(self, identifier: int, author: str) -> None:
        author = author.strip()
        if not author:
            raise ValueError("Укажите имя ответственного за допуск")
        with self.book.transaction():
            model = self.calibration(identifier)
            if model["approved_at"] is not None:
                raise ValueError("Калибровка уже допущена")
            issues = json.loads(model["diagnostics"])["approval_issues"]
            if issues:
                raise ValueError("\n".join(issues))
            self.book.approve(identifier, author)

    def _approved_model(self, identifier: int) -> tuple[Row, Calibration]:
        row = self.calibration(identifier)
        if row["approved_at"] is None:
            raise ValueError("Сначала допустите калибровку в журнале")
        if hashlib.sha256(row["model"]).hexdigest() != row["digest"]:
            raise ValueError("Контрольная сумма калибровки не совпадает")
        return row, Calibration.load(io.BytesIO(row["model"]))

    def approved_file_id(self, path: Path) -> int:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        row = self.book.approved_by_digest(digest)
        if row is None:
            raise ValueError("Этот NPZ не соответствует допущенной калибровке в текущем проекте")
        return row["id"]

    def analyze(self, calibration_id: int, measurement_id: int) -> AnalysisRun:
        with self.book.transaction():
            calibration, model = self._approved_model(calibration_id)
            measurement = self.project.get(measurement_id, active_only=True)
            result, prediction = calculation.evaluate(self.project, model, measurement)
            result.update(
                {
                    "model_sha256": calibration["digest"],
                    "filename": measurement["filename"],
                    "calibration_version": calibration["calculation_version"],
                    "calculation_version": ADVISORY_VERSION,
                    "session": measurement["session_id"],
                    "preparation": measurement["prep_code"],
                    "sample_code": self.project.sample_info(measurement).code,
                    "sample_id": measurement["sample_id"],
                    "processing": json.loads(measurement["processing"]),
                }
            )
            identifier = self.book.insert_prediction(calibration_id, measurement_id, _json(result), dict(result))
        return AnalysisRun(identifier, model, result, prediction)

    def predictions(self) -> list[Row]:
        return self.book.predictions()

    def freeze(self, name: str, calibration_id: int, codes: dict[str, int]) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Укажите название слепого опыта")
        with self.book.transaction():
            calibration, model = self._approved_model(calibration_id)
            inputs = json.loads(calibration["inputs"])
            model_digests = {item["digest"] for item in inputs}
            model_preparations = {name_key(item.get("preparation") or "") for item in inputs}
            if not inputs or "" in model_preparations:
                raise ValueError(
                    "Укажите приготовления всех эталонов и контрольных бланков, затем создайте версию калибровки"
                )
            sample_ids = set()
            for identifier in codes.values():
                row = self.project.get(identifier, active_only=True)
                if row["sample_id"] is None or row["prep_code"] is None:
                    raise ValueError(f"Для замера № {identifier} нужны коды бутылки и пробы")
                if row["sample_id"] in sample_ids:
                    raise ValueError("Выберите одно измерение для каждого кода пробы")
                sample_ids.add(row["sample_id"])
                if row["digest"] in model_digests:
                    raise ValueError(f"Замер № {identifier} использован при построении калибровки")
                if name_key(row["prep_code"]) in model_preparations:
                    raise ValueError(
                        f"Замер № {identifier}: приготовление «{row['prep_code']}» уже использовано в калибровке"
                    )
            payload = calculation.freeze_payload(self.project, model, calibration["digest"], codes)
            payload["experiment_id"] = uuid4().hex
            for entry in payload["predictions"].values():
                row = self.project.get(entry["id"])
                entry["processing"] = json.loads(row["processing"])
                entry["sample_id"] = row["sample_id"]
            canonical = _json(payload)
            digest = hashlib.sha256(canonical.encode()).hexdigest()
            identifier = self.book.insert_frozen(name, calibration_id, digest, canonical, payload["predictions"])
        return identifier

    def frozen_file_id(self, path: Path) -> int:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        identifiers = self.book.frozen_ids_by_digest(digest)
        if not identifiers:
            raise ValueError("Файл протокола не совпадает с зафиксированной записью текущего проекта")
        if len(identifiers) > 1:
            raise ValueError("Этот протокол совпадает с несколькими старыми опытами. Выберите запись в журнале")
        return identifiers[0]

    def blind_runs(self) -> list[Row]:
        return self.book.blind_runs()

    def score(self, identifier: int, key: object) -> RecoveryResult:
        with self.book.transaction():
            run = self.book.blind_run(identifier)
            if run is None:
                raise ValueError("Слепой опыт не найден")
            if self.book.is_scored(identifier):
                raise ValueError("Сверка уже сохранена. Для новой сверки создайте отдельный слепой опыт.")
            if hashlib.sha256(run["protocol"].encode()).hexdigest() != run["digest"]:
                raise ValueError("Контрольная сумма зафиксированного протокола не совпадает")
            frozen = json.loads(run["protocol"])
            key = BlindKey.model_validate(key).model_dump(mode="json")
            result = calculation.score_payload(frozen, key)
            result["protocol_sha256"] = run["digest"]
            result["calculation_version"] = ADVISORY_VERSION
            self.book.insert_score(identifier, run["calibration_id"], _json(key), _json(result), frozen, key)
        return result
