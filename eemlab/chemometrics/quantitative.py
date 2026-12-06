from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import BinaryIO

import numpy as np
from scipy.ndimage import find_objects, label
from scipy.optimize import nnls

from eemlab.core.models import EEM
from eemlab.preprocessing import analysis_grid

MIN_SPECTRAL_COVERAGE = 0.80
MIN_TEMPLATE_ENERGY_COVERAGE = 0.80
MAX_CONDITION_NUMBER = 10_000.0


def _condition(design):
    norms = np.linalg.norm(design, axis=0)
    if np.any(norms == 0) or design.shape[0] < design.shape[1]:
        return np.inf
    return float(np.linalg.cond(design / norms))


@dataclass(frozen=True)
class Standard:
    concentration: float
    matrix: EEM


@dataclass(frozen=True)
class Calibration:
    names: tuple[str, ...]
    ex: np.ndarray
    em: np.ndarray
    mode: tuple
    valid: np.ndarray
    templates: np.ndarray
    windows: np.ndarray
    roi_slope: np.ndarray
    roi_intercept: np.ndarray
    roi_lod: np.ndarray
    nnls_lod: np.ndarray
    weights: np.ndarray
    baseline: np.ndarray
    linearity: np.ndarray
    limits: np.ndarray
    profile_warnings: tuple[str, ...]
    smoothing_radius: int = 0
    smoothing_step_nm: float = 0.0

    def similarity(self):
        templates = self.templates[self.valid]
        norms = np.linalg.norm(templates, axis=0)
        return (templates.T @ templates) / np.outer(norms, norms)

    def save(self, path: Path):

        with path.open("xb") as out:
            self.write(out)

    def write(self, out):
        np.savez_compressed(out, **{**vars(self), "mode": json.dumps(self.mode), "schema": 1})

    @classmethod
    def load(cls, path: Path | BinaryIO) -> Calibration:
        with np.load(path, allow_pickle=False) as data:
            if data["schema"].item() != 1:
                raise ValueError("Неизвестный формат калибровки")
            fields = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
            if "smoothing_radius" in fields:
                fields["smoothing_radius"] = int(fields["smoothing_radius"].item())
            if "smoothing_step_nm" in fields:
                fields["smoothing_step_nm"] = float(fields["smoothing_step_nm"].item())
            fields["mode"] = tuple(json.loads(fields["mode"].item()))
            fields["names"] = tuple(fields["names"].tolist())
            fields["profile_warnings"] = tuple(fields["profile_warnings"].tolist())
            return cls(**fields)


def align_for_model(matrix: EEM, mode, ex, em, smoothing_radius=0, smoothing_step_nm=0.0):
    if matrix.unit != "R.U." or matrix.mode != mode:
        raise ValueError("Замер и калибровка должны иметь одинаковый режим и единицы R.U.")
    if matrix.smoothing_radius != smoothing_radius or (
        smoothing_radius and not np.allclose(np.diff(matrix.em), smoothing_step_nm)
    ):
        raise ValueError("У замера и калибровки разные настройки сглаживания")
    return analysis_grid(matrix, ex, em)


def calibrate(
    series: dict[str, list[Standard]], blanks: list[EEM], roi: Mapping[str, Sequence[float]], *, grid=None
) -> Calibration:
    if not series or len(blanks) < 3:
        raise ValueError("Нужны серии эталонов и минимум три независимых контрольных бланка")
    anchor = blanks[0]
    if anchor.unit != "R.U." or anchor.mode is None or None in anchor.mode:
        raise ValueError("Нужны замеры в R.U. с подтверждённым режимом")
    ex, em = (anchor.ex, anchor.em) if grid is None else grid
    smoothing_radius = anchor.smoothing_radius
    smoothing_step = float(anchor.em[1] - anchor.em[0]) if smoothing_radius else 0.0
    alignment = (anchor.mode, ex, em, smoothing_radius, smoothing_step)
    blanks = [align_for_model(matrix, *alignment) for matrix in blanks]
    series = {
        name: [Standard(s.concentration, align_for_model(s.matrix, *alignment)) for s in group]
        for name, group in series.items()
    }
    anchor = blanks[0]
    measurements = blanks + [s.matrix for group in series.values() for s in group]
    valid = np.logical_and.reduce([m.valid for m in measurements])
    x, y = np.meshgrid(anchor.ex, anchor.em)

    valid &= y > x
    if not valid.any():
        raise ValueError("У замеров калибровки нет общих валидных точек")
    zero = np.stack([m.values for m in blanks])
    noise = np.std(zero[:, valid], axis=0, ddof=1)
    positive = noise[noise > 0]
    if not positive.size:
        raise ValueError("Бланки не позволяют оценить шум")
    floor = np.median(positive) * 0.1
    weights = np.zeros(valid.shape)
    weights[valid] = 1 / np.maximum(noise, floor)
    templates, windows, slopes, intercepts = [], [], [], []
    roi_lod, scores, limits, warnings = [], [], [], []
    for name, group in series.items():
        lo_ex, hi_ex, lo_em, hi_em = roi[name]
        bounds = [lo_ex, hi_ex, lo_em, hi_em]
        if not np.all(np.isfinite(bounds)) or lo_ex > hi_ex or lo_em > hi_em:
            raise ValueError(f"{name}: окно ROI задано неверно")
        window = valid & (x >= lo_ex) & (x <= hi_ex) & (y >= lo_em) & (y <= hi_em)
        doses = np.array([s.concentration for s in group], dtype=float)
        if not window.any() or not np.isfinite(doses).all() or np.any(doses <= 0) or np.unique(doses).size < 4:
            raise ValueError(f"{name}: нужны непустое окно ROI и минимум четыре известные ненулевые дозы")
        batch = np.stack([item.matrix.values for item in group])
        reference = np.mean(zero[:, valid], axis=0)
        signal = np.concatenate((zero[:, valid], batch[:, valid])) - reference
        concentrations = np.concatenate((np.zeros(len(blanks)), doses))
        design = np.column_stack((concentrations, np.ones(len(concentrations))))
        fit = np.linalg.lstsq(design, signal, rcond=None)[0]
        template = np.full(valid.shape, np.nan)
        template[valid] = fit[0]
        roi_values = np.concatenate((zero[:, window], batch[:, window])).sum(axis=1)
        slope, intercept = np.linalg.lstsq(design, roi_values, rcond=None)[0]
        if slope <= 0:
            raise ValueError(f"{name}: сигнал ROI не растёт с концентрацией")
        predicted = design @ [slope, intercept]
        r2 = 1 - np.sum((roi_values - predicted) ** 2) / np.sum((roi_values - roi_values.mean()) ** 2)
        ordered = np.unique(doses)
        means = [np.mean(batch[doses == dose][:, window].sum(axis=1)) for dose in ordered]
        if r2 < 0.95 or np.any(np.diff(means) <= 0):
            warnings.append(f"{name}: проверьте линейность и тушение на верхних дозах")
        templates.append(template)
        windows.append(window)
        slopes.append(slope)
        intercepts.append(intercept)
        roi_lod.append(3 * np.std(zero[:, window].sum(axis=1), ddof=1) / slope)
        scores.append(r2)
        limits.append((ordered[0], ordered[-1]))
    templates = np.stack(templates, axis=-1)
    if np.linalg.matrix_rank(templates[valid]) < len(series):
        raise ValueError("Эталоны линейно зависимы на общей сетке")
    weighted = templates[valid] * weights[valid, None]
    condition = _condition(weighted)
    if condition > MAX_CONDITION_NUMBER:
        raise ValueError(
            f"Эталоны плохо различимы в калибровке: обусловленность {condition:.3g} "
            f"при пределе {MAX_CONDITION_NUMBER:g}"
        )

    blank_estimates = np.linalg.lstsq(weighted, (zero[:, valid] * weights[valid]).T, rcond=None)[0]
    nnls_lod = 3 * blank_estimates.std(axis=1, ddof=1)
    if np.any(nnls_lod <= 0) or np.any(np.asarray(roi_lod) <= 0):
        raise ValueError("Контрольные бланки не позволяют оценить ненулевой порог обнаружения")
    baseline = np.full(valid.shape, np.nan)
    baseline[valid] = zero[:, valid].mean(axis=0)
    return Calibration(
        tuple(series),
        anchor.ex,
        anchor.em,
        anchor.mode,
        valid,
        templates,
        np.stack(windows),
        np.array(slopes),
        np.array(intercepts),
        np.array(roi_lod),
        nnls_lod,
        weights,
        baseline,
        np.array(scores),
        np.array(limits),
        tuple(warnings),
        smoothing_radius,
        smoothing_step,
    )


@dataclass(frozen=True)
class Prediction:
    roi: np.ndarray
    nnls: np.ndarray
    interval: np.ndarray
    residual: np.ndarray
    reconstructed: np.ndarray
    unexplained_fraction: float | None
    warnings: tuple[str, ...]
    related_groups: tuple[dict, ...]
    residual_regions: tuple[dict, ...]
    measured: EEM
    condition_number: float
    template_energy_coverage: tuple[float, ...]


def _residual_regions(ex, em, residual, weights, valid):

    snr = np.where(valid, residual * weights, 0)
    labels, _ = label(snr > 5)
    regions = []
    for component, region in enumerate(find_objects(labels), 1):
        in_region = labels[region] == component
        if not in_region.any():
            continue
        ii, jj = np.where(in_region)
        y = em[ii + region[0].start]
        x = ex[jj + region[1].start]
        regions.append(
            {
                "ex_nm": [float(x.min()), float(x.max())],
                "em_nm": [float(y.min()), float(y.max())],
                "points": int(in_region.sum()),
                "peak_snr": float(snr[region][in_region].max()),
            }
        )
    return tuple(sorted(regions, key=lambda item: (-item["points"], -item["peak_snr"])))


def predict(model: Calibration, matrix: EEM, *, bootstrap=150, seed=0) -> Prediction:
    matrix = align_for_model(matrix, model.mode, model.ex, model.em, model.smoothing_radius, model.smoothing_step_nm)
    if bootstrap < 0:
        raise ValueError("Число повторов бутстрэп должно быть неотрицательным")
    valid = model.valid & matrix.valid
    n = len(model.names)
    if not valid.any():
        raise ValueError("У пробы и калибровки нет общих валидных точек")
    coverage = valid.sum() / model.valid.sum()
    design = model.templates[valid] * model.weights[valid, None]
    reference = model.templates[model.valid] * model.weights[model.valid, None]
    reference_energy = np.square(reference).sum(axis=0)
    retained_energy = np.divide(
        np.square(design).sum(axis=0),
        reference_energy,
        out=np.zeros_like(reference_energy),
        where=reference_energy > 0,
    )
    if coverage < MIN_SPECTRAL_COVERAGE or retained_energy.min() < MIN_TEMPLATE_ENERGY_COVERAGE:
        raise ValueError(
            f"Покрытие спектра {coverage:.1%}, минимальное покрытие энергии эталона {retained_energy.min():.1%}. "
            f"Требуется не менее {MIN_SPECTRAL_COVERAGE:.0%} и {MIN_TEMPLATE_ENERGY_COVERAGE:.0%} соответственно"
        )
    condition = _condition(design)
    if condition > MAX_CONDITION_NUMBER:
        raise ValueError(
            f"Эталоны плохо различимы в замере: обусловленность {condition:.3g} при пределе {MAX_CONDITION_NUMBER:g}"
        )
    response = (matrix.values[valid] - model.baseline[valid]) * model.weights[valid]
    if np.linalg.matrix_rank(design) < n:
        raise ValueError("Общих валидных точек недостаточно, чтобы различить эталоны")
    coeff, _ = nnls(design, response)
    roi = np.full(n, np.nan)
    for i, window in enumerate(model.windows):
        if np.all(matrix.valid[window]):
            roi[i] = max(0, (matrix.values[window].sum() - model.roi_intercept[i]) / model.roi_slope[i])
    indices = np.nonzero(valid)[1]
    blocks = [np.flatnonzero(indices == j) for j in np.unique(indices)]
    rng = np.random.default_rng(seed)
    solutions = []
    if len(blocks) > 1:
        for _ in range(bootstrap):
            idx = np.concatenate([blocks[j] for j in rng.integers(len(blocks), size=len(blocks))])
            if _condition(design[idx]) <= MAX_CONDITION_NUMBER:
                try:
                    solutions.append(nnls(design[idx], response[idx])[0])
                except RuntimeError:
                    continue
    interval = np.percentile(solutions, [2.5, 97.5], axis=0).T if len(solutions) >= 30 else np.full((n, 2), np.nan)
    reconstructed = np.full(valid.shape, np.nan)
    residual = np.full(valid.shape, np.nan)
    reconstructed[valid] = model.baseline[valid] + model.templates[valid] @ coeff
    residual[valid] = matrix.values[valid] - reconstructed[valid]
    denominator = np.dot(matrix.values[valid], matrix.values[valid])
    positive = np.maximum(0, residual[valid])
    fraction = float(np.dot(positive, positive) / denominator) if denominator > 0 else None
    warnings = list(model.profile_warnings)
    if bootstrap and len(solutions) < 30:
        warnings.append("Колонок Ex недостаточно для устойчивого интервала бутстрэп")
    if fraction is not None and fraction > 0.20:
        warnings.append("Библиотека эталонов не объясняет значительную часть сигнала")
    regions = _residual_regions(model.ex, model.em, residual, model.weights, valid)
    if regions:
        strongest = regions[0]
        x0, x1 = strongest["ex_nm"]
        y0, y1 = strongest["em_nm"]
        warnings.append(f"Необъяснённый положительный сигнал: Ex {x0:g}–{x1:g} нм, Em {y0:g}–{y1:g} нм")
    if regions or (fraction is not None and fraction > 0.20):
        warnings.append("Причины для проверки: сигнал вне библиотеки, влияние матрицы воды или неподходящий бланк.")
    similarity = model.similarity()
    groups = []
    for i, j in combinations(range(n), 2):
        if similarity[i, j] > 0.90:
            warnings.append(f"Эталоны «{model.names[i]}» и «{model.names[j]}» спектрально похожи")
            groups.append(
                {
                    "substances": [model.names[i], model.names[j]],
                    "cosine": float(similarity[i, j]),
                    "combined_mg_l": float(coeff[i] + coeff[j]),
                }
            )
    return Prediction(
        roi,
        coeff,
        interval,
        residual,
        reconstructed,
        fraction,
        tuple(warnings),
        tuple(groups),
        regions,
        matrix,
        condition,
        tuple(map(float, retained_energy)),
    )
