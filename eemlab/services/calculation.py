from __future__ import annotations

import json
from sqlite3 import Row
from typing import Literal

import numpy as np

from eemlab.chemometrics.quantitative import Calibration, Prediction, Standard, align_for_model, calibrate, predict
from eemlab.core.constants import ADVISORY_VERSION
from eemlab.core.models import EEM
from eemlab.core.schemas import BlindKey, CalibrationManifest, CodedMeasurements
from eemlab.services.results import (
    AnalysisResult,
    CalibrationCurve,
    CalibrationDiagnostics,
    DoseEstimate,
    FrozenExperiment,
    RecoveryPair,
    RecoveryResult,
)
from eemlab.storage.project import Project


def _number(value):
    return float(value) if np.isfinite(value) else None


def _qc(row):
    return json.loads(row["qc"])


def _calibration_input(project: Project, identifier: int, role: str, seen: set[str]) -> EEM:
    row = project.get(int(identifier), active_only=True)
    if row["role"] != role or _qc(row)["status"] == "REJECT" or row["blank_id"] is None:
        raise ValueError(f"Замер {identifier} должен быть пригодной пробой {role} с вычтенным бланком")
    if row["digest"] in seen:
        raise ValueError(f"Замер {identifier} повторяет исходный CSV другой точки калибровки")
    seen.add(row["digest"])
    project.assert_dilution(row)
    return project.load_processed(row)


def build(project: Project, definition: object) -> tuple[Calibration, CalibrationDiagnostics]:
    definition = CalibrationManifest.model_validate(definition)
    seen: set[str] = set()
    blanks = [_calibration_input(project, i, "BLANK", seen) for i in definition.blank_controls]
    series, windows = {}, {}
    for name, spec in definition.substances.items():
        windows[name] = spec.roi
        series[name] = [Standard(s.mg_l, _calibration_input(project, s.id, "PURE_STD", seen)) for s in spec.standards]
    grid = definition.grid.axes() if definition.grid is not None else None
    model = calibrate(series, blanks, windows, grid=grid)
    curves: dict[str, CalibrationCurve] = {}
    for i, (name, batch) in enumerate(series.items()):
        window = model.windows[i]
        curves[name] = {
            "mg_l": [0.0] * len(blanks) + [entry.concentration for entry in batch],
            "roi_signal": [
                float(
                    align_for_model(
                        matrix, model.mode, model.ex, model.em, model.smoothing_radius, model.smoothing_step_nm
                    )
                    .values[window]
                    .sum()
                )
                for matrix in [*blanks, *(entry.matrix for entry in batch)]
            ],
            "slope": float(model.roi_slope[i]),
            "intercept": float(model.roi_intercept[i]),
        }
    return model, {
        "curves": curves,
        "substances": list(model.names),
        "roi_r2": model.linearity.tolist(),
        "roi_lod_mg_l": model.roi_lod.tolist(),
        "nnls_lod_mg_l": model.nnls_lod.tolist(),
        "validated_range_mg_l": model.limits.tolist(),
        "cosine_similarity": model.similarity().tolist(),
        "warnings": list(model.profile_warnings),
    }


def _method(values, limit, model):
    return {
        name: {
            "mg_l": _number(value),
            "lod_mg_l": float(lod),
            "status": (
                "unavailable"
                if not np.isfinite(value)
                else "below_lod"
                if value < lod
                else "above_calibration"
                if value > window[1]
                else "below_calibration"
                if value < window[0]
                else "detected"
            ),
        }
        for name, value, lod, window in zip(model.names, values, limit, model.limits)
    }


def evaluate(project: Project, model: Calibration, row: Row) -> tuple[AnalysisResult, Prediction | None]:
    qc = _qc(row)
    result: AnalysisResult = {"id": row["id"], "sha256": row["digest"], "qc": qc["status"]}
    if qc["status"] == "REJECT":
        return {**result, "refusal": "; ".join(qc["messages"])}, None
    try:
        project.assert_dilution(row)
        matrix = project.load_processed(row)
        prediction = predict(model, matrix)
    except (ValueError, RuntimeError) as exc:
        return {**result, "refusal": str(exc)}, None
    matrix = prediction.measured
    retained = model.valid & matrix.valid
    result.update(
        {
            "spectral_coverage": float(retained.sum() / model.valid.sum()),
            "nnls_condition_number": prediction.condition_number,
            "template_energy_coverage": dict(zip(model.names, prediction.template_energy_coverage)),
            "roi_coverage": {
                name: float((window & matrix.valid).sum() / window.sum())
                for name, window in zip(model.names, model.windows)
            },
            "roi": _method(prediction.roi, model.roi_lod, model),
            "nnls": _method(prediction.nnls, model.nnls_lod, model),
            "nnls_intervals_mg_l": {
                name: [_number(a), _number(b)] for name, (a, b) in zip(model.names, prediction.interval)
            },
            "positive_residual_fraction": prediction.unexplained_fraction,
            "residual_regions": list(prediction.residual_regions),
            "similar_reference_groups": list(prediction.related_groups),
            "warnings": list(prediction.warnings),
        }
    )
    return result, prediction


def freeze_payload(project: Project, model: Calibration, digest: str, entries: object) -> FrozenExperiment:
    codes = CodedMeasurements.model_validate(entries).root
    predictions: dict[str, AnalysisResult] = {}
    seen: set[str] = set()
    for code, identifier in codes.items():
        row = project.get(int(identifier), active_only=True)
        if row["role"] != "BLIND_TEST" or row["digest"] in seen:
            raise ValueError(f"{code}: нужен отдельный исходный CSV с ролью BLIND_TEST")
        seen.add(row["digest"])
        result, _ = evaluate(project, model, row)
        info = project.sample_info(row)
        predictions[code] = {
            **result,
            "preparation": row["prep_code"],
            "sample_code": info.code,
            "base_code": info.base_code,
        }
    return {
        "schema": 1,
        "version": ADVISORY_VERSION,
        "model_sha256": digest,
        "predictions": predictions,
        "substances": list(model.names),
        "calibration_min_mg_l": dict(zip(model.names, model.limits[:, 0].tolist())),
        "lod_mg_l": {
            "roi": dict(zip(model.names, model.roi_lod.tolist())),
            "nnls": dict(zip(model.names, model.nnls_lod.tolist())),
        },
    }


def _estimate(prediction: AnalysisResult, method: Literal["roi", "nnls"], name: str) -> DoseEstimate | None:
    by_substance = prediction.get("roi", {}) if method == "roi" else prediction.get("nnls", {})
    return by_substance.get(name)


def score_payload(frozen: FrozenExperiment, key: object) -> RecoveryResult:
    expected = BlindKey.model_validate(key).pairs
    predictions = frozen["predictions"]
    known = frozen["substances"]
    rows: list[RecoveryPair] = []
    used_samples = set()
    baseline_codes = set()
    for pair in expected:
        sample, base = pair.sample, pair.base
        concentrations = pair.added_mg_l
        if (
            sample not in predictions
            or base not in predictions
            or sample == base
            or sample in used_samples
            or sample in baseline_codes
            or base in used_samples
            or any(name not in known for name in concentrations)
        ):
            raise ValueError(f"Некорректная пара в ключе: {sample}, {base}")
        sample_prep = predictions[sample].get("preparation")
        base_prep = predictions[base].get("preparation")
        if sample_prep and base_prep and sample_prep != base_prep:
            raise ValueError(f"{sample} и {base}: указаны разные коды бутылки или приготовления")
        linked_base = predictions[sample].get("base_code")
        if linked_base and linked_base != predictions[base].get("sample_code"):
            raise ValueError(f"{sample}: указанная исходная проба расходится с журналом")
        used_samples.add(sample)
        baseline_codes.add(base)
        methods: tuple[Literal["roi", "nnls"], ...] = ("roi", "nnls")
        for method in methods:
            for name in known:
                added = concentrations.get(name, 0.0)
                sample_estimate = _estimate(predictions[sample], method, name)
                base_estimate = _estimate(predictions[base], method, name)
                a = sample_estimate.get("mg_l") if sample_estimate else None
                b = base_estimate.get("mg_l") if base_estimate else None
                delta = a - b if a is not None and b is not None else None
                lod = frozen["lod_mg_l"][method][name]
                detected = delta >= lod if delta is not None else None
                a_status = sample_estimate.get("status") if sample_estimate else None
                b_status = base_estimate.get("status") if base_estimate else None
                rows.append(
                    {
                        "sample_status": a_status,
                        "base_status": b_status,
                        "below_lod_dose": 0 < added < lod,
                        "low_range": 0 < added <= max(lod, frozen.get("calibration_min_mg_l", {}).get(name, lod)),
                        "mixture": sum(q > 0 for q in concentrations.values()) > 1,
                        "sample": sample,
                        "base": base,
                        "method": method,
                        "substance": name,
                        "added_mg_l": added,
                        "recovered_mg_l": delta,
                        "absolute_error_mg_l": abs(delta - added) if delta is not None else None,
                        "detected": detected,
                    }
                )
    unpaired = sorted(set(predictions) - used_samples - baseline_codes)
    if unpaired:
        raise ValueError("Ключ неполный. Проверьте коды: " + ", ".join(unpaired))
    summary: dict[str, dict[str, float | int | None]] = {}
    for method in ("roi", "nnls"):
        selected = [r for r in rows if r["method"] == method]
        misses = [r for r in selected if r["added_mg_l"] > 0 and r["detected"] is False]
        errors = [
            r["absolute_error_mg_l"] for r in selected if r["added_mg_l"] > 0 and r["absolute_error_mg_l"] is not None
        ]
        segment_errors = {}
        for label, field in (("low_range", "low_range"), ("mixture", "mixture")):
            segment = [
                error
                for r in selected
                if r.get(field) and r["added_mg_l"] > 0 and (error := r["absolute_error_mg_l"]) is not None
            ]
            segment_errors[f"{label}_mean_absolute_error_mg_l"] = float(np.mean(segment)) if segment else None
            segment_errors[f"{label}_max_absolute_error_mg_l"] = max(segment) if segment else None
        summary[method] = {
            **segment_errors,
            "added": sum(r["added_mg_l"] > 0 for r in selected),
            "detected_additions": sum(r["added_mg_l"] > 0 and r["detected"] is True for r in selected),
            "missed": len(misses),
            "false_positives": sum(r["added_mg_l"] == 0 and r["detected"] is True for r in selected),
            "refusals": sum(r["detected"] is None for r in selected),
            "above_calibration": sum("above_calibration" in (r["sample_status"], r["base_status"]) for r in selected),
            "low_dose_count": sum(r["below_lod_dose"] for r in selected),
            "low_dose_detected": sum(r["below_lod_dose"] and r["detected"] is True for r in selected),
            "mixture_additions": sum(r["mixture"] and r["added_mg_l"] > 0 for r in selected),
            "mixture_detected": sum(r["mixture"] and r["added_mg_l"] > 0 and r["detected"] is True for r in selected),
            "mean_absolute_error_mg_l": float(np.mean(errors)) if errors else None,
            "max_absolute_error_mg_l": max(errors) if errors else None,
        }
    return {"summary": summary, "rows": rows, "unpaired_codes": []}
