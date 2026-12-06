from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from eemlab.core.models import EEM

PEAK_WINDOWS = {
    "A": (230, 260, 380, 460),
    "B": (265, 285, 290, 330),
    "T": (265, 285, 320, 365),
    "M": (290, 320, 370, 420),
    "C": (320, 370, 420, 500),
    "Chl": (400, 450, 670, 690),
}
INDEX_NAMES = ("FI", "BIX", "HIX", "Раман проба / бланк")


@dataclass(frozen=True)
class Value:
    value: float | None
    status: str
    ex: float | None = None
    em: float | None = None


def _bracket(axis, target, gap_limit):
    at = int(np.searchsorted(axis, target))
    if at < len(axis) and axis[at] == target:
        return at, at, 0.0
    if not 0 < at < len(axis) or axis[at] - axis[at - 1] > gap_limit:
        raise ValueError(f"{target:g} нм вне подходящей сетки")
    return at - 1, at, (target - axis[at - 1]) / (axis[at] - axis[at - 1])


def _trace(data: EEM, excitation: float, emission: np.ndarray) -> np.ndarray:
    ex_left, ex_right, wx = _bracket(data.ex, excitation, 10)
    points = []
    for wavelength in emission:
        i, j, wy = _bracket(data.em, wavelength, 2)
        block = data.values[np.ix_((i, j), (ex_left, ex_right))]
        if not data.valid[np.ix_((i, j), (ex_left, ex_right))].all() or not np.isfinite(block).all():
            raise ValueError(f"Маска при Ex={excitation:g}, Em={wavelength:g} нм")
        edges = block @ np.array([1 - wx, wx])
        points.append((1 - wy) * edges[0] + wy * edges[1])
    return np.array(points)


def _ratio(data, name):
    try:
        if name == "HIX":
            low, high = np.arange(300, 346), np.arange(435, 481)
            a = float(np.trapezoid(_trace(data, 254, low), low))
            b = float(np.trapezoid(_trace(data, 254, high), high))
            numerator, denominator = b, a + b
            if a < 0:
                raise ValueError("Отрицательная площадь коротковолнового участка")
        else:
            excitation, numerator_nm, denominator_nm = (370, 470, 520) if name == "FI" else (310, 380, 430)
            numerator, denominator = _trace(data, excitation, np.array([numerator_nm, denominator_nm]))
        if numerator < 0 or denominator <= 0:
            raise ValueError("Отрицательный сигнал или нулевой знаменатель")
        estimate = float(numerator / denominator)
        if not np.isfinite(estimate):
            raise ValueError("Отношение вне числового диапазона")
        return Value(estimate, "Ориентировочно" if data.unit != "R.U." else "Рассчитано")
    except ValueError as exc:
        return Value(None, str(exc))


def _peak(data, bounds):
    x0, x1, y0, y1 = bounds
    x, y = np.meshgrid(data.ex, data.em)
    region = (x0 <= x) & (x <= x1) & (y0 <= y) & (y <= y1)
    valid = region & data.valid & np.isfinite(data.values)
    if not valid.any():
        return Value(None, "В окне нет валидных измерений")
    i, j = np.unravel_index(np.argmax(np.where(valid, data.values, -np.inf)), valid.shape)
    if data.values[i, j] <= 0:
        return Value(None, "В окне нет положительного сигнала")
    status = f"Максимум по измеренным точкам ({valid.sum()}/{region.sum()})"
    return Value(float(data.values[i, j]), status, float(data.ex[j]), float(data.em[i]))


def summarize(
    data: EEM,
    quality: str,
    sample_raman: float | None = None,
    blank_raman: float | None = None,
    *,
    has_blank: bool = False,
) -> dict[str, Value]:
    if quality == "REJECT":
        return {name: Value(None, "Замер отклонён входным контролем") for name in (*INDEX_NAMES, *PEAK_WINDOWS)}
    values = {name: _ratio(data, name) for name in INDEX_NAMES[:3]}
    if not has_blank:
        raman = Value(None, "Нет подтверждённого бланка")
    else:
        blank, sample = blank_raman, sample_raman
        raman = (
            Value(sample / blank, "До вычитания бланка")
            if blank is not None and blank > 0 and sample is not None and sample >= 0
            else Value(None, "Нет пригодной рамановской полосы в паре")
        )
    values[INDEX_NAMES[3]] = raman
    values.update((name, _peak(data, bounds)) for name, bounds in PEAK_WINDOWS.items())
    return values
