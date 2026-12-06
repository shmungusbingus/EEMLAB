from __future__ import annotations

import json

import pandas as pd

from eemlab.chemometrics import parafac
from eemlab.reports import laboratory as lab_reports


def passport(project, rows):
    records = []
    for row in rows:
        sample = project.sample_info(row)
        meta = json.loads(row["metadata"])
        processing = json.loads(row["processing"])
        qc = json.loads(row["qc"])
        records.append(
            {
                "ID": row["id"],
                "Файл": row["filename"],
                "SHA-256 CSV": row["digest"],
                "Серия": sample.session,
                "Дата съёмки": sample.real_date,
                "Приготовление": sample.preparation,
                "Проба": sample.code,
                "Роль": sample.role,
                "Повтор": sample.repeat,
                "Разбавление": sample.dilution,
                "Бланк, ID": row["blank_id"],
                "Щель Ex, нм": meta.get("ex_slit"),
                "Щель Em, нм": meta.get("em_slit"),
                "PMT": meta.get("pmt"),
                "Фильтр Ex": meta.get("ex_filter"),
                "Фильтр Em": meta.get("em_filter"),
                "Corrected spectra": meta.get("corrected"),
                "Плановый Ex Start, нм": meta.get("ex_start"),
                "Плановый Ex Stop, нм": meta.get("ex_stop"),
                "Плановый Em Start, нм": meta.get("em_start"),
                "Плановый Em Stop, нм": meta.get("em_stop"),
                "Режим": json.dumps(meta.get("mode"), ensure_ascii=False),
                "Ex, нм": str(meta.get("ex_range") or ""),
                "Em, нм": str(meta.get("em_range") or ""),
                "QC": qc["status"],
                "Замечания QC": " · ".join(qc["messages"]),
                "Единицы": processing["unit"],
                "Версия обработки": processing.get("version"),
                "Настройки обработки": json.dumps(processing.get("settings", {}), ensure_ascii=False, sort_keys=True),
                "Площадь Рамана": processing.get("raman_area"),
                "SHA-256 поглощения": processing.get("absorbance_digest"),
                "Примечания обработки": " · ".join(processing.get("messages", [])),
            }
        )
    return pd.DataFrame(records)


def export_indices(target, parameters, values, version):
    lab_reports.export_tables(
        target,
        "Спектральные индексы",
        {"Индексы": values, "Паспорт замеров": parameters},
        [
            f"Версия расчёта {version}.",
            "Индексы без подтверждённого бланка ориентировочные. Для пропусков указана причина.",
        ],
    )


def export_parafac(target, parameters, group, results, version, *, figures=()):
    report = parafac.report(group, results)
    summary, weights = [], []
    for model in report["models"]:
        rank = model["rank"]
        similarity = model["split_half_similarity"]
        summary.append(
            {
                "Ранг": rank,
                "Относительная ошибка": model["relative_error_on_observed"],
                "Итераций": model["iterations"],
                "Сходимость": model["converged"],
                "Split-half": model["split_half_status"],
                "Сходство по компонентам": " · ".join(f"{value:.4f}" for value in similarity) if similarity else None,
            }
        )
        for identifier, values in zip(group.ids, model["relative_sample_weights"]):
            weights.extend(
                {"Ранг": rank, "ID": identifier, "Компонент": index, "Вес": weight}
                for index, weight in enumerate(values, 1)
            )
    parameters = parameters.copy()
    parameters["Участие в разложении"] = parameters["ID"].isin(group.ids).map({True: "Да", False: "Нет"})
    lines = [
        f"Версия расчёта {version}. {report['solver']}.",
        report["interpretation"],
        f"Ex {group.ex[0]:g}–{group.ex[-1]:g} нм ({len(group.ex)} точек). "
        f"Em {group.em[0]:g}–{group.em[-1]:g} нм ({len(group.em)} точек).",
        f"Валидных точек {report['valid_points']}. Исключено маской {report['masked_points']}. "
        f"Отрицательных значений приравнено к нулю {group.clipped}.",
        "Веса компонентов относительные. Для химической идентификации и оценок в мг/л нужна калибровка.",
        *group.excluded,
    ]
    lab_reports.export_tables(
        target,
        "Групповое разложение PARAFAC",
        {"Ранги": pd.DataFrame(summary), "Веса": pd.DataFrame(weights), "Паспорт замеров": parameters},
        lines,
        figures=figures,
    )


def export_indices_csv(target, values):
    values.to_csv(target, index=False, sep=";", encoding="utf-8-sig")
