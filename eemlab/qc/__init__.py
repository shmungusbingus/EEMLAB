from __future__ import annotations

import numpy as np

from eemlab.core.models import QC, RawEEM, Status

QC_SATURATION = 990.0
MASK_SATURATION = 995.0
EX_MIN = 230.0


def scatter_mask(ex, em, width: float, include_raman: bool = False):
    mask = (np.abs(em - ex) <= width) | (np.abs(em - 2 * ex) <= 1.5 * width)
    if include_raman:
        mask |= np.abs((1 / ex - 1 / em) - 0.00034) <= 0.000045
    return mask


def inspect(raw: RawEEM) -> QC:
    messages = list(raw.warnings)
    status = Status.WARN if messages else Status.OK
    p = raw.instrument
    lo, hi = raw.em_range
    ex_min, ex_max = float(raw.excitation.min()), float(raw.excitation.max())
    if hi < 550 or (p.em_stop is not None and hi < p.em_stop - 5) or (p.em_start is not None and lo > p.em_start + 5):
        status = Status.REJECT
        messages.append(f"Неполный Em: {lo:g}–{hi:g} нм; план до {p.em_stop or 550:g} нм")
    if (
        ex_max - ex_min < 100
        or np.unique(raw.excitation[raw.excitation >= EX_MIN]).size < 5
        or (p.ex_stop is not None and ex_max < p.ex_stop - 5)
        or (p.ex_start is not None and ex_min > p.ex_start + 5)
    ):
        status = Status.REJECT
        messages.append(f"Неполный диапазон Ex: {ex_min:g}–{ex_max:g} нм")
    if None in p.mode:
        status = max(status, Status.WARN)
        messages.append("Паспорт режима неполный; ширина маски при неизвестных щелях 30 нм")
    total = useful = 0
    for ex, (em, y) in zip(raw.excitation, raw.columns):
        saturated = y >= QC_SATURATION
        total += int(np.count_nonzero(saturated))
        useful += int(
            np.count_nonzero(
                saturated & (ex >= EX_MIN) & (em > ex + p.width) & ~scatter_mask(ex, em, p.width, include_raman=True)
            )
        )
    if useful:
        status = max(status, Status.WARN)
        messages.append(
            f"Зашкал вне полос рассеяния: {useful} точек. "
            "Для пересъёмки разбавьте пробу в 5–10 раз или уменьшите щели."
        )
    return QC(status, tuple(messages), useful, total)
