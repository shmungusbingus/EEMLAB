from __future__ import annotations

from typing import Any, NamedTuple, TypedDict

from eemlab.chemometrics.quantitative import Calibration, Prediction


class DoseEstimate(TypedDict):
    mg_l: float | None
    lod_mg_l: float
    status: str


class AnalysisResult(TypedDict, total=False):
    id: int
    sha256: str
    qc: str
    refusal: str
    roi: dict[str, DoseEstimate]
    nnls: dict[str, DoseEstimate]
    nnls_intervals_mg_l: dict[str, list[float | None]]
    roi_coverage: dict[str, float]
    spectral_coverage: float
    nnls_condition_number: float
    template_energy_coverage: dict[str, float]
    positive_residual_fraction: float | None
    residual_regions: list[dict[str, Any]]
    similar_reference_groups: list[dict[str, Any]]
    warnings: list[str]
    model_sha256: str
    filename: str
    calibration_version: str | None
    calculation_version: str
    session: str | None
    preparation: str | None
    sample_code: str | None
    base_code: str | None
    sample_id: int | None
    processing: dict[str, Any]


class AnalysisRun(NamedTuple):
    identifier: int
    calibration: Calibration
    result: AnalysisResult
    prediction: Prediction | None


class CalibrationCurve(TypedDict):
    mg_l: list[float]
    roi_signal: list[float]
    slope: float
    intercept: float


class CalibrationDiagnostics(TypedDict, total=False):
    curves: dict[str, CalibrationCurve]
    substances: list[str]
    roi_r2: list[float]
    roi_lod_mg_l: list[float]
    nnls_lod_mg_l: list[float]
    validated_range_mg_l: list[list[float]]
    cosine_similarity: list[list[float]]
    warnings: list[str]
    approval_issues: list[str]


class FrozenExperiment(TypedDict, total=False):
    schema: int
    version: str
    model_sha256: str
    predictions: dict[str, AnalysisResult]
    substances: list[str]
    calibration_min_mg_l: dict[str, float]
    lod_mg_l: dict[str, dict[str, float]]
    experiment_id: str


class RecoveryPair(TypedDict):
    sample_status: str | None
    base_status: str | None
    below_lod_dose: bool
    low_range: bool
    mixture: bool
    sample: str
    base: str
    method: str
    substance: str
    added_mg_l: float
    recovered_mg_l: float | None
    absolute_error_mg_l: float | None
    detected: bool | None


class RecoveryResult(TypedDict, total=False):
    summary: dict[str, dict[str, float | int | None]]
    rows: list[RecoveryPair]
    unpaired_codes: list[str]
    protocol_sha256: str
    calculation_version: str
