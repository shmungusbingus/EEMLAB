from __future__ import annotations

from dataclasses import replace

import numpy as np

from eemlab.core.models import EEM, RawEEM
from eemlab.qc import EX_MIN, MASK_SATURATION, QC_SATURATION, scatter_mask


def _interpolate(x, values, target, bad=None):
    result = np.interp(target, x, values, left=np.nan, right=np.nan)
    if bad is None:
        return result
    right = np.searchsorted(x, target).clip(0, len(x) - 1)
    left = np.where(x[right] == target, right, np.maximum(right - 1, 0))
    return np.where(bad[left] | bad[right], np.nan, result)


def _matrix(raw: RawEEM, em: np.ndarray, *, mask_saturation: bool) -> tuple[np.ndarray, np.ndarray]:
    ex = np.unique(raw.excitation)
    result = np.full((len(em), len(ex)), np.nan)
    for j, wavelength in enumerate(ex):
        column_values, rejected = [], np.zeros(len(em), dtype=bool)
        for i in np.flatnonzero(raw.excitation == wavelength):
            axis, y = raw.columns[i]
            value = _interpolate(axis, y, em)
            if mask_saturation:
                useful = (axis > wavelength + raw.instrument.width) & ~scatter_mask(
                    wavelength,
                    axis,
                    raw.instrument.width,
                    include_raman=True,
                )
                saturated = y >= np.where(useful, QC_SATURATION, MASK_SATURATION)
                masked = _interpolate(axis, y, em, saturated)
                rejected |= np.isfinite(value) & ~np.isfinite(masked)
            column_values.append(value)
        values = np.asarray(column_values)
        count = np.isfinite(values).sum(axis=0)
        np.divide(np.nansum(values, axis=0), count, out=result[:, j], where=count > 0)
        result[rejected, j] = np.nan
    return ex, result


def raw_grid(raw: RawEEM) -> EEM:

    em = np.unique(np.concatenate([axis for axis, _ in raw.columns]))
    if raw.layout == "paired":
        em = np.arange(np.ceil(em[0]), np.floor(em[-1]) + 1)
    ex, values = _matrix(raw, em, mask_saturation=False)
    return EEM(ex, em, values, np.isfinite(values), "о.е.", mode=raw.instrument.mode)


def _raman(em, ex, values) -> float | None:
    idx = np.flatnonzero(ex == 350)
    region = (em >= 380) & (em <= 428)
    axis = em[region]
    if not idx.size or not axis.size or axis[0] != 380 or axis[-1] != 428:
        return None
    segment = values[region, idx[0]]
    if not np.all(np.isfinite(segment)):
        return None
    baseline = np.interp(axis, axis[[0, -1]], segment[[0, -1]])
    return float(np.trapezoid(segment - baseline, axis))


def measured_raman_area(raw: RawEEM) -> float | None:
    em = np.arange(380.0, 429.0)
    ex, values = _matrix(raw, em, mask_saturation=True)
    return _raman(em, ex, values)


def _rayleigh_drop(em, ex, values, blank_ex, blank_values):
    ratios = []
    for wavelength in np.intersect1d(ex, blank_ex):
        if 250 <= wavelength <= 350:
            band = np.abs(em - wavelength) <= 5
            sample = values[band, np.searchsorted(ex, wavelength)]
            reference = blank_values[band, np.searchsorted(blank_ex, wavelength)]
            if band.sum() == 11 and np.isfinite(sample).all() and np.isfinite(reference).all():
                observed = sample.max() - min(sample[0], sample[-1])
                expected = reference.max() - min(reference[0], reference[-1])
                if expected > 0:
                    ratios.append(observed / expected)
    return len(ratios) >= 3 and np.median(ratios) < 0.5


def preprocess(
    raw: RawEEM,
    *,
    blank: RawEEM | None = None,
    session: str | None = None,
    blank_session: str | None = None,
    dilution: float = 1.0,
    absorbance: tuple[np.ndarray, np.ndarray] | None = None,
) -> EEM:
    if not np.isfinite(dilution) or dilution < 1:
        raise ValueError("Коэффициент разбавления должен быть конечным и ≥ 1")
    if blank is not None and (
        not session
        or session != blank_session
        or None in raw.instrument.mode
        or raw.instrument.mode != blank.instrument.mode
    ):
        raise ValueError("Бланк должен иметь подтверждённую серию и совпадающий режим прибора")
    lo, hi = raw.em_range
    em = np.arange(np.ceil(lo), np.floor(hi) + 1)
    if em.size < 2:
        raise ValueError("Недостаточная сетка Em для обработки")
    ex, values = _matrix(raw, em, mask_saturation=True)
    messages = []
    area = None
    unit = "о.е."
    if blank is None:
        messages.append("Бланк не подтверждён: вычитание и нормировка недоступны; полоса Рамана скрыта")
    else:
        bx, baseline = _matrix(blank, em, mask_saturation=True)
        area = measured_raman_area(blank)
        if area is None or area <= 0:
            raise ValueError("В бланке нет пригодной рамановской полосы при Ex=350 нм, Em=380–428 нм")
        sample_area = _raman(em, ex, values)
        raman_drop = sample_area is not None and sample_area < area / 2
        rayleigh_drop = _rayleigh_drop(em, ex, values, bx, baseline)
        if raman_drop or rayleigh_drop:
            bands = (
                "Раман и диагональ Рэлея"
                if raman_drop and rayleigh_drop
                else ("Раман" if raman_drop else "Диагональ Рэлея")
            )
            messages.append(
                f"{bands}: сигнал ниже половины бланка. Проверьте самопоглощение, "
                "разбавьте пробу в 10–20 раз или приложите спектр поглощения."
            )
        common, si, bi = np.intersect1d(ex, bx, return_indices=True)
        if not common.size:
            raise ValueError("У пробы и бланка нет общих измеренных Ex")
        matched = np.full_like(values, np.nan)
        matched[:, si] = baseline[:, bi]
        values = (values - matched) / area * dilution
        unit = "R.U."
    keep = ex >= EX_MIN
    ex, values = ex[keep], values[:, keep]
    if not ex.size:
        raise ValueError("В файле нет столбцов Ex ≥ 230 нм")
    if absorbance is not None:
        axis, absorption = (np.asarray(a, dtype=float) for a in absorbance)
        if (
            axis.ndim != 1
            or axis.shape != absorption.shape
            or axis.size < 2
            or not np.isfinite(axis).all()
            or not np.isfinite(absorption).all()
            or not np.all(np.diff(axis) > 0)
        ):
            raise ValueError("Спектр поглощения должен иметь возрастающую шкалу и конечные значения")
        density = _interpolate(axis, absorption, ex) + _interpolate(axis, absorption, em)[:, None]
        if np.any(density > 1.5):
            messages.append("Суммарная оптическая плотность > 1,5; эти точки исключены")
        values *= 10 ** (np.where(density <= 1.5, density, np.nan) / 2)
    x, y = np.meshgrid(ex, em)
    width = raw.instrument.width
    valid = np.isfinite(values) & ~scatter_mask(x, y, width, include_raman=blank is None)
    values[valid & (y <= x - width)] = 0
    values[~valid] = np.nan
    return EEM(ex, em, values, valid, unit, area, tuple(messages), raw.instrument.mode)


def overlap(a: EEM, b: EEM) -> tuple[EEM, EEM]:
    ex, left_ex, right_ex = np.intersect1d(a.ex, b.ex, return_indices=True)
    em, left_em, right_em = np.intersect1d(a.em, b.em, return_indices=True)
    if not len(ex) or not len(em):
        raise ValueError("Нет общей сетки измерений")
    left_grid, right_grid = np.ix_(left_em, left_ex), np.ix_(right_em, right_ex)
    left, right = a.values[left_grid], b.values[right_grid]
    valid = a.valid[left_grid] & b.valid[right_grid]
    return (
        EEM(ex, em, np.where(valid, left, np.nan), valid, a.unit, mode=a.mode),
        EEM(ex, em, np.where(valid, right, np.nan), valid, b.unit, mode=b.mode),
    )


def _resample_axis(axis, values, target, max_gap):
    right = np.searchsorted(axis, target).clip(0, len(axis) - 1)
    previous = np.maximum(0, right - 1)
    right = np.where(np.isclose(axis[previous], target, rtol=0, atol=1e-9), previous, right)
    exact = np.isclose(axis[right], target, rtol=0, atol=1e-9)
    left = np.where(exact, right, np.maximum(0, right - 1))
    gaps = axis[right] - axis[left]
    weight = np.divide(target - axis[left], gaps, out=np.zeros(len(target)), where=gaps > 0)[:, None]
    mapped = values[left] * (1 - weight) + values[right] * weight
    covered = (target >= axis[0] - 1e-9) & (target <= axis[-1] + 1e-9) & (gaps <= max_gap + 1e-9)
    return np.where(covered[:, None], mapped, np.nan)


def analysis_grid(matrix: EEM, ex: np.ndarray, em: np.ndarray) -> EEM:
    if np.array_equal(matrix.ex, ex) and np.array_equal(matrix.em, em):
        return matrix
    values = np.where(matrix.valid, matrix.values, np.nan)
    values = _resample_axis(matrix.em, values, em, 2)
    values = _resample_axis(matrix.ex, values.T, ex, 10).T
    return replace(matrix, ex=ex, em=em, values=values, valid=np.isfinite(values), visual_values=None)


def smooth_valid(matrix: EEM, radius: int) -> EEM:
    if radius == 0:
        return matrix
    values = matrix.values.copy()
    valid = matrix.valid & (matrix.em[:, None] > matrix.ex)
    for column, support in enumerate(valid.T):
        boundaries = np.flatnonzero(np.diff(np.r_[False, support, False]))
        for start, stop in boundaries.reshape(-1, 2):
            segment = matrix.values[start:stop, column]
            i = np.arange(len(segment))
            left = np.maximum(0, i - radius)
            right = np.minimum(len(segment), i + radius + 1)
            cumulative = np.r_[0.0, np.cumsum(segment)]
            values[start:stop, column] = (cumulative[right] - cumulative[left]) / (right - left)
    return replace(matrix, values=values, smoothing_radius=radius, visual_values=None)


def prepare_matrix(matrix, settings):
    if settings.grid is not None:
        matrix = analysis_grid(matrix, *settings.grid.axes())
    return smooth_valid(matrix, settings.smoothing_radius)
