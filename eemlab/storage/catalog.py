from __future__ import annotations

import hashlib
import json
import math

from eemlab.core.identifiers import name_key
from eemlab.preprocessing import measured_raman_area


def ensure_substance(db, name):
    name = name.strip()
    if not name:
        raise ValueError("Укажите название вещества")
    key = name_key(name)
    db.execute("INSERT OR IGNORE INTO substances (name, name_key) VALUES (?, ?)", (name, key))
    return db.execute("SELECT id FROM substances WHERE name_key=?", (key,)).fetchone()[0]


def model_substances(db, identifier):
    return {
        row["model_name"]: row["substance_id"]
        for row in db.execute(
            "SELECT model_name, substance_id FROM calibration_substances WHERE calibration_id=?",
            (identifier,),
        )
    }


def record_predictions(db, calibration, substances, result, *, run_id=None, blind_id=None, code=None):
    rows = []
    for name, substance in substances.items():
        for method in ("roi", "nnls"):
            entry = result.get(method, {}).get(name, {})
            lower, upper = (
                result.get("nnls_intervals_mg_l", {}).get(name, (None, None)) if method == "nnls" else (None, None)
            )
            refusal = result.get("refusal")
            rows.append(
                (
                    result["id"],
                    result.get("sample_id"),
                    calibration,
                    substance,
                    name,
                    run_id,
                    blind_id,
                    code,
                    method,
                    "refusal" if refusal else entry.get("status", "unavailable"),
                    entry.get("mg_l"),
                    entry.get("lod_mg_l"),
                    lower,
                    upper,
                    refusal,
                )
            )
    db.executemany(
        """INSERT INTO predictions
        (measurement_id, sample_id, calibration_id, substance_id, model_name, quantitative_run_id, blind_run_id,
         blind_code, method, status, mg_l, lod_mg_l, interval_low_mg_l, interval_high_mg_l, refusal)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )


def record_revealed_doses(db, blind_id, substances, frozen, key):
    rows = []
    for pair in key["pairs"]:
        sample = frozen["predictions"][pair["sample"]].get("sample_id")
        if sample is None:
            continue
        rows.extend(
            (sample, substances[name], float(pair["added_mg_l"].get(name, 0)), blind_id) for name in substances
        )
    db.executemany(
        """INSERT INTO sample_ground_truth
        (sample_id, substance_id, added_concentration, unit, is_hidden_until_unlock, blind_run_id)
        VALUES (?, ?, ?, 'мг/л', 1, ?)""",
        rows,
    )


def backfill_catalog(db):
    mapping = {}
    historic_doses = {}
    for model in db.execute("SELECT id, manifest, inputs FROM calibration_models"):
        manifest = json.loads(model["manifest"])
        series_by_name = manifest.get("substances", {})
        substances = {name: ensure_substance(db, name) for name in series_by_name}
        mapping[model["id"]] = substances
        db.executemany(
            "INSERT INTO calibration_substances VALUES (?, ?, ?)",
            [(model["id"], sid, name) for name, sid in substances.items()],
        )
        snapshots = {item["id"]: item for item in json.loads(model["inputs"])}
        for name, series in series_by_name.items():
            for entry in series["standards"]:
                sample_id = snapshots.get(entry["id"], {}).get("sample_id")
                if sample_id is not None:
                    historic_doses.setdefault((sample_id, substances[name]), set()).add(entry["mg_l"])
    for (sample, substance), doses in historic_doses.items():
        if len(doses) == 1:
            record_standard(db, sample, substance, next(iter(doses)))
    for run in db.execute("SELECT * FROM quantitative_runs"):
        result = json.loads(run["result"])
        record_predictions(db, run["calibration_id"], mapping[run["calibration_id"]], result, run_id=run["id"])
    for run in db.execute("SELECT * FROM blind_runs"):
        payload = json.loads(run["protocol"])
        substances = mapping[run["calibration_id"]]
        for code, result in payload["predictions"].items():
            record_predictions(db, run["calibration_id"], substances, result, blind_id=run["id"], code=code)
        score = db.execute("SELECT key FROM blind_scores WHERE blind_id=?", (run["id"],)).fetchone()
        if score:
            record_revealed_doses(db, run["id"], substances, payload, json.loads(score["key"]))


def _known_dose(concentration, unit):
    if not math.isfinite(concentration) or concentration < 0:
        raise ValueError("Концентрация должна быть конечной и неотрицательной")
    if not unit.strip():
        raise ValueError("Укажите единицу концентрации")
    return concentration, unit.strip()


def record_standard(db, sample_id, substance, concentration):
    if sample_id is None:
        return
    row = db.execute(
        """SELECT added_concentration, unit FROM sample_ground_truth
                        WHERE sample_id=? AND substance_id=? AND blind_run_id IS NULL""",
        (sample_id, substance),
    ).fetchone()
    if row is not None:
        if row["unit"] != "мг/л" or not math.isclose(row["added_concentration"], concentration, rel_tol=1e-10):
            raise ValueError(f"Доза эталона расходится с известным составом пробы № {sample_id}")
        return
    db.execute(
        """INSERT INTO sample_ground_truth
        (sample_id, substance_id, added_concentration, unit, is_hidden_until_unlock)
        VALUES (?, ?, ?, 'мг/л', 0)""",
        (sample_id, substance, concentration),
    )


class Catalog:
    def __init__(self, project):
        self.project = project
        self.db = project.db

    def substances(self):
        return list(self.db.execute("SELECT * FROM substances ORDER BY name_key"))

    def sessions(self):
        return list(self.db.execute("SELECT * FROM sessions ORDER BY id"))

    def session(self, code: str):
        return self.db.execute("SELECT * FROM sessions WHERE id=?", (code,)).fetchone()

    def preparations(self):
        return list(self.db.execute("SELECT * FROM preparations ORDER BY code"))

    def samples(self):
        return list(
            self.db.execute("""
            SELECT samples.*, base.code AS base_code
            FROM samples LEFT JOIN samples base ON base.id=samples.base_id ORDER BY samples.prep_code, samples.code
        """)
        )

    def save_substance(self, name, category, unit, peak_ex, peak_em, notes, *, identifier=None):
        name = name.strip()
        key = name_key(name)
        if not key:
            raise ValueError("Укажите название вещества")
        for value in (peak_ex, peak_em):
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ValueError("Длина волны должна быть конечной и положительной")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self.db.execute("SELECT id FROM substances WHERE name_key=?", (key,)).fetchone()
            if current is not None and identifier != current["id"]:
                raise ValueError("В справочнике уже есть вещество с таким названием")
            identifier = ensure_substance(self.db, name) if identifier is None else identifier
            self.db.execute(
                """UPDATE substances SET name=?, name_key=?, category=?, unit_default=?,
                               peak_ex_hint=?, peak_em_hint=?, notes=? WHERE id=?""",
                (name, key, category or None, unit or None, peak_ex, peak_em, notes, identifier),
            )
        return identifier

    def save_preparation(self, code, origin_type, brand_name, notes, *, create=False):
        code = code.strip()
        if not code:
            raise ValueError("Укажите код источника или приготовления")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if create and self.db.execute("SELECT 1 FROM preparations WHERE code=?", (code,)).fetchone():
                raise ValueError("Источник или приготовление с таким кодом уже есть")
            self.db.execute(
                """INSERT INTO preparations (code, origin_type, brand_name, notes) VALUES (?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET origin_type=excluded.origin_type,
                brand_name=excluded.brand_name, notes=excluded.notes""",
                (code, origin_type or None, brand_name or None, notes),
            )

    def save_session(self, identifier, name, real_date, operator, notes, blank_id, *, create=False):
        from datetime import date

        identifier = identifier.strip()
        if not identifier:
            raise ValueError("Укажите код серии")
        if real_date:
            date.fromisoformat(real_date)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if create and self.db.execute("SELECT 1 FROM sessions WHERE id=?", (identifier,)).fetchone():
                raise ValueError("Серия с таким кодом уже есть")
            mode_hash = area = None
            if blank_id is not None:
                blank = self.project.get(blank_id, active_only=True)
                if (
                    blank["role"] != "BLANK"
                    or blank["session_id"] != identifier
                    or json.loads(blank["qc"])["status"] == "REJECT"
                ):
                    raise ValueError("Выберите пригодный бланк этой серии")
                raw = self.project.load_raw(blank)
                mode = raw.instrument.mode
                area = measured_raman_area(raw)
                if None in mode or area is None or area <= 0:
                    raise ValueError("Не удалось подтвердить режим и положительную площадь Рамана бланка")
                mode_hash = hashlib.sha256(json.dumps(mode, ensure_ascii=False).encode()).hexdigest()
            self.db.execute(
                """INSERT INTO sessions
                (id, name, real_date, operator, notes, blank_measurement_id, instrument_mode_hash, raman_area)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                real_date=excluded.real_date, operator=excluded.operator, notes=excluded.notes,
                blank_measurement_id=excluded.blank_measurement_id, instrument_mode_hash=excluded.instrument_mode_hash,
                raman_area=excluded.raman_area""",
                (identifier, name or None, real_date or None, operator or None, notes, blank_id, mode_hash, area),
            )

    def save_sample_notes(self, identifier, notes):
        with self.db:
            self.db.execute("UPDATE samples SET notes=? WHERE id=?", (notes, identifier))

    def composition(self, sample_id):
        return list(
            self.db.execute(
                """
            SELECT sample_ground_truth.*, substances.name, blind_runs.name AS run_name
            FROM sample_ground_truth JOIN substances ON substances.id=sample_ground_truth.substance_id
            LEFT JOIN blind_scores ON blind_scores.blind_id=sample_ground_truth.blind_run_id
            LEFT JOIN blind_runs ON blind_runs.id=blind_scores.blind_id
            WHERE sample_id=? AND (is_hidden_until_unlock=0 OR blind_scores.blind_id IS NOT NULL)
            ORDER BY substance_id, sample_ground_truth.id
        """,
                (sample_id,),
            )
        )

    def record_known_dose(self, sample_id, substance_id, concentration, unit):
        concentration, unit = _known_dose(concentration, unit)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            sample = self.db.execute("SELECT role FROM samples WHERE id=?", (sample_id,)).fetchone()
            if sample is None or sample["role"] == "BLIND_TEST":
                raise ValueError("Состав слепой пробы вводится только при сверке с зафиксированным протоколом")
            self.db.execute(
                """INSERT INTO sample_ground_truth
                (sample_id, substance_id, added_concentration, unit, is_hidden_until_unlock)
                VALUES (?, ?, ?, ?, 0) ON CONFLICT(sample_id, substance_id) WHERE blind_run_id IS NULL
                DO UPDATE SET added_concentration=excluded.added_concentration, unit=excluded.unit""",
                (sample_id, substance_id, concentration, unit),
            )
