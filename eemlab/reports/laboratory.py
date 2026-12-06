from __future__ import annotations

import textwrap

import pandas as pd
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.figure import Figure
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def frames(kind, result):
    if kind == "blind":
        captions = {
            "added": "Внесено",
            "detected_additions": "Найдено",
            "missed": "Пропуски",
            "false_positives": "Ложные срабатывания",
            "refusals": "Отказы",
            "above_calibration": "Выше диапазона",
            "low_dose_count": "Дозы ниже LOD",
            "low_dose_detected": "Дозы ниже LOD, найдено",
            "mixture_additions": "Добавки в смесях",
            "mixture_detected": "Добавки в смесях, найдено",
            "mean_absolute_error_mg_l": "Средняя абсолютная ошибка, мг/л",
            "max_absolute_error_mg_l": "Максимальная абсолютная ошибка, мг/л",
            "low_range_mean_absolute_error_mg_l": "Малые дозы, средняя ошибка, мг/л",
            "low_range_max_absolute_error_mg_l": "Малые дозы, максимальная ошибка, мг/л",
            "mixture_mean_absolute_error_mg_l": "Смеси, средняя ошибка, мг/л",
            "mixture_max_absolute_error_mg_l": "Смеси, максимальная ошибка, мг/л",
        }
        summary = (
            pd.DataFrame.from_dict(result["summary"], orient="index")
            .reindex(index=["roi", "nnls"], columns=list(captions))
            .rename(columns=captions)
        )
        summary.index = summary.index.str.upper()
        summary.index.name = "Метод"
        pairs = pd.DataFrame(
            result["rows"],
            columns=[
                "sample",
                "base",
                "method",
                "substance",
                "added_mg_l",
                "recovered_mg_l",
                "absolute_error_mg_l",
                "detected",
                "sample_status",
                "base_status",
                "below_lod_dose",
                "low_range",
                "mixture",
            ],
        )
        return {"Метрики": summary.reset_index(), "Пары проб": pairs}
    concentrations = [
        {
            "Метод": method.upper(),
            "Вещество": substance,
            "Оценка, мг/л": None if entry["status"] == "below_lod" else entry["mg_l"],
            "LOD, мг/л": entry["lod_mg_l"],
            "Статус": entry["status"],
        }
        for method in ("roi", "nnls")
        for substance, entry in sorted(result.get(method, {}).items())
    ]
    limits = [
        {"Вещество": name, "Нижняя оценка, мг/л": limits[0], "Верхняя оценка, мг/л": limits[1]}
        for name, limits in sorted(result.get("nnls_intervals_mg_l", {}).items())
    ]
    similar = [
        {
            "Эталоны": " + ".join(group["substances"]),
            "Косинус": group["cosine"],
            "Суммарная оценка NNLS, мг/л": group["combined_mg_l"],
        }
        for group in result.get("similar_reference_groups", [])
    ]
    output = {"Концентрации": pd.DataFrame(concentrations), "Блочный бутстрэп NNLS": pd.DataFrame(limits)}
    if similar:
        output["Похожие эталоны"] = pd.DataFrame(similar)
    return output


def description(kind, result):
    if kind == "blind":
        return [
            "SHA-256 протокола " + result["protocol_sha256"],
            f"Версия сверки {result.get('calculation_version') or '—'}",
            "Коды вне сверки: " + (", ".join(result["unpaired_codes"]) or "—"),
        ]
    lines = [
        result.get("filename", ""),
        f"Замер № {result['id']} · QC {result['qc']}",
        f"Расчёт {result.get('calculation_version') or '—'} · калибровка {result.get('calibration_version') or '—'}",
        "SHA-256 модели " + result["model_sha256"],
    ]
    if "refusal" in result:
        return [*lines, "Причина отказа: " + result["refusal"]]
    if result.get("spectral_coverage") is not None:
        lines.append(f"Покрытие калибровочной области: {result['spectral_coverage']:.1%}")
    if "template_energy_coverage" in result:
        lines.append(
            "Покрытие энергии эталонов: "
            + ", ".join(
                f"{name} {coverage:.1%}" for name, coverage in sorted(result["template_energy_coverage"].items())
            )
        )
        lines.append(f"Число обусловленности NNLS: {result['nnls_condition_number']:.4g}")
    return lines + [
        *result.get("warnings", []),
        "Интервалы NNLS отражают чувствительность к выбору спектральных столбцов.",
    ]


def _xlsx(target, tables, lines):
    with pd.ExcelWriter(target, engine="openpyxl") as writer:
        for name, frame in {"Паспорт": pd.DataFrame({"Описание": lines}), **tables}.items():
            frame.to_excel(writer, sheet_name=name, index=False)
            sheet = writer.sheets[name]
            sheet.freeze_panes = "A2"
            if frame.columns.size:
                sheet.auto_filter.ref = sheet.dimensions
            for cells in sheet.iter_cols():
                width = max((len(str(cell.value or "")) for cell in cells), default=12)
                sheet.column_dimensions[get_column_letter(cells[0].column)].width = min(82, max(14, width + 2))
                for cell in cells:
                    if cell.data_type == "f":
                        cell.data_type = "s"
                    if cell.row == 1:
                        cell.fill = PatternFill("solid", fgColor="243C58")
                        cell.font = Font(color="FFFFFF", bold=True)
                    cell.alignment = Alignment(vertical="center")


def _pdf(target, title, tables, lines, figures):
    pages = [[title, *lines]]
    for name, table in tables.items():
        lines = []
        for record in table.to_dict(orient="records"):
            fields = []
            for key, value in record.items():
                if pd.isna(value):
                    value = "—"
                elif isinstance(value, float):
                    value = f"{value:.5g}"
                fields.append(f"{key} = {value}")
            lines.extend(textwrap.wrap("  ·  ".join(fields), width=116))
            lines.append("")
        pages.append([name, *lines] if lines else [name, "Нет строк для отчёта."])
    with PdfPages(target, metadata={"Title": title, "CreationDate": None, "ModDate": None}) as pdf:
        for content in pages:
            wrapped = [line for text in content[1:] for line in (textwrap.wrap(text, width=116) or [""])]
            for offset in range(0, max(1, len(wrapped)), 30):
                fig = Figure(figsize=(11.7, 8.3))
                fig.text(0.07, 0.91, content[0], fontsize=19)
                if wrapped:
                    fig.text(
                        0.07, 0.85, "\n".join(wrapped[offset : offset + 30]), fontsize=10, va="top", linespacing=1.35
                    )
                pdf.savefig(fig)
        for figure in figures:
            pdf.savefig(figure)


def export(target, kind, title, result):
    export_tables(target, title, frames(kind, result), description(kind, result))


def export_tables(target, title, tables, lines, *, figures=()):
    if target.suffix.lower() == ".xlsx":
        _xlsx(target, tables, lines)
    elif target.suffix.lower() == ".pdf":
        _pdf(target, title, tables, lines, figures)
    else:
        raise ValueError("Для отчёта выберите расширение .xlsx или .pdf")
