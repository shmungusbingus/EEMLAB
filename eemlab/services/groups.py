import json
from sqlite3 import Row

import numpy as np
import pandas as pd

from eemlab.chemometrics.indices import PEAK_WINDOWS, summarize
from eemlab.chemometrics.parafac import Group
from eemlab.core.models import EEM
from eemlab.preprocessing import measured_raman_area
from eemlab.storage.project import Project


def prepare(project: Project, rows: list[Row], *, analysis_type: str | None = None) -> Group:
    matrices: list[EEM] = []
    accepted = []
    excluded = []
    seen = set()
    for row in rows:
        filename = row["filename"]
        qc = json.loads(row["qc"])["status"]
        if qc == "REJECT" or row["role"] == "BLANK":
            reason = "отклонён входным контролем" if qc == "REJECT" else "бланк"
            excluded.append(f"{filename} · {reason}")
            continue
        if row["digest"] in seen:
            excluded.append(f"{filename} · дубликат CSV")
            continue
        seen.add(row["digest"])
        accepted.append(row)
        matrices.append(project.load_processed(row))
    if len(matrices) < 4:
        raise ValueError("Для разложения выберите хотя бы четыре разных пригодных замера")
    mode, unit = matrices[0].mode, matrices[0].unit
    expected_units = {"exploratory": "о.е.", "normalized": "R.U."}
    if analysis_type is not None and analysis_type not in expected_units:
        raise ValueError("Неизвестный режим PARAFAC")
    if analysis_type is not None and any(m.unit != expected_units[analysis_type] for m in matrices):
        raise ValueError(f"Для выбранного режима PARAFAC нужны замеры в {expected_units[analysis_type]}")
    if (
        mode is None
        or None in mode
        or any(
            m.mode != mode or m.unit != unit or m.smoothing_radius != matrices[0].smoothing_radius for m in matrices
        )
    ):
        raise ValueError("Выберите замеры с одинаковым режимом прибора, единицами и сглаживанием")
    if matrices[0].smoothing_radius:
        step = matrices[0].em[1] - matrices[0].em[0]
        if any(not np.allclose(np.diff(matrix.em), step) for matrix in matrices):
            raise ValueError("Для сглаженных спектров PARAFAC нужен одинаковый шаг Em")
    ex = matrices[0].ex
    em = matrices[0].em
    for matrix in matrices[1:]:
        ex = np.intersect1d(ex, matrix.ex)
        em = np.intersect1d(em, matrix.em)

    if len(em) >= 2 and np.all(np.diff(em) == 1):
        em = em[::2]
    if min(len(em), len(ex)) < 4:
        raise ValueError("У замеров слишком мало общих длин волн")
    spectra, masks = [], []
    for matrix in matrices:
        ix = np.ix_(np.searchsorted(matrix.em, em), np.searchsorted(matrix.ex, ex))
        observed = matrix.values[ix]
        valid = matrix.valid[ix] & np.isfinite(observed) & (em[:, None] > ex)
        if not (valid & (observed > 0)).any():
            raise ValueError("У одного из замеров нет положительного сигнала на общей сетке")
        spectra.append(observed)
        masks.append(valid)
    values, mask = np.stack(spectra), np.stack(masks)
    clipped = int(np.count_nonzero(mask & (values < 0)))
    return Group(
        tuple(r["id"] for r in accepted),
        tuple(r["filename"] for r in accepted),
        tuple(r["prep_code"] for r in accepted),
        mode,
        unit,
        ex,
        em,
        np.where(mask, np.maximum(values, 0), 0),
        mask,
        tuple(excluded),
        clipped,
    )


def index_table(project: Project, rows: list[Row]) -> pd.DataFrame:
    columns = ["ID", "Файл", "QC", "Показатель", "Значение", "Единицы", "Ex, нм", "Em, нм", "Примечание"]
    records: list[list[object]] = []
    for row in rows:
        data = project.load_processed(row)
        qc = json.loads(row["qc"])["status"]
        blank_id = row["blank_id"]
        blank = sample = None
        if blank_id is not None and qc != "REJECT":
            blank = measured_raman_area(project.load_raw(project.get(blank_id)))
            sample = measured_raman_area(project.load_raw(row))
        values = summarize(data, qc, sample, blank, has_blank=blank_id is not None)
        unit = data.unit
        records.extend(
            [
                row["id"],
                row["filename"],
                qc,
                name,
                item.value,
                unit if name in PEAK_WINDOWS else "отношение",
                item.ex,
                item.em,
                item.status,
            ]
            for name, item in values.items()
        )
    return pd.DataFrame(records, columns=columns, dtype=object)
