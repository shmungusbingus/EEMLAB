import csv
import json
from collections import Counter
from pathlib import Path

from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.figure import Figure

from eemlab.preprocessing import raw_grid
from eemlab.visualization.spectra import measurement_figure


def _summary_rows(project):
    rows = project.records()
    counts = Counter(row["digest"] for row in rows)
    yield [
        "Файл",
        "ID",
        "QC",
        "Совпадений файла в проекте",
        "Ex мин",
        "Ex макс",
        "Em мин",
        "Em макс",
        "Щель Ex",
        "Щель Em",
        "PMT",
        "Серия",
        "Проба",
        "Единицы",
        "Зашкал вне масок",
        "Всего у потолка",
        "Версия обработки",
        "Настройки обработки",
        "Замечания",
    ]
    for row in rows:
        qc, meta, info = (json.loads(row[name]) for name in ("qc", "metadata", "processing"))
        yield [
            row["filename"],
            row["id"],
            qc["status"],
            counts[row["digest"]],
            *meta["ex_range"],
            *meta["em_range"],
            meta["ex_slit"],
            meta["em_slit"],
            meta["pmt"],
            row["session_id"],
            row["prep_code"],
            info["unit"],
            qc["useful_saturated"],
            qc["total_saturated"],
            info.get("version"),
            json.dumps(info.get("settings", {}), ensure_ascii=False, sort_keys=True),
            " | ".join(dict.fromkeys(qc["messages"] + info["messages"])),
        ]


def export_csv(project, target: Path):
    with target.open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out, delimiter=";")
        writer.writerows(_summary_rows(project))


def export_excel(project, target: Path):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    sheet = book.active
    sheet.title = "Контроль качества"
    for row in _summary_rows(project):
        sheet.append(row)
        for cell, value in zip(sheet[sheet.max_row], row):
            if isinstance(value, str):
                cell.data_type = "s"
    sheet.freeze_panes = "D2"
    sheet.auto_filter.ref = sheet.dimensions
    widths = [47, 7, 11, 16, 11, 11, 11, 11, 11, 11, 13, 16, 16, 12, 16, 16, 15, 36, 67]
    for i, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(i)].width = width
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="243C58")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    sheet.row_dimensions[1].height = 30
    for cells in sheet.iter_rows(min_row=2):
        cells[-1].alignment = Alignment(wrap_text=True, vertical="center")
        cells[2].font = Font(color={"OK": "185C46", "WARN": "9D5100", "REJECT": "A32235"}[cells[2].value], bold=True)
        sheet.row_dimensions[cells[0].row].height = 43
    book.save(target)


def export_pdf(project, target: Path, *, palette=None):
    rows = project.records()
    if not rows:
        raise ValueError("В проекте ещё нет измерений")
    count = Counter(json.loads(r["qc"])["status"] for r in rows)
    title = Figure(figsize=(11.7, 8.3), layout="constrained")
    ax = title.add_subplot()
    ax.axis("off")
    ax.text(0.02, 0.92, "Контроль спектров Cary Eclipse", fontsize=24)
    ax.text(
        0.02,
        0.83,
        f"Замеров: {len(rows)} · Уникальных файлов: {len({r['digest'] for r in rows})}\n"
        f"OK: {count['OK']}    WARN: {count['WARN']}    REJECT: {count['REJECT']}",
        fontsize=13,
    )
    for i, line in enumerate(
        [
            "Оси карты: возбуждение Ex и эмиссия Em, нм.",
            "Серые области на карте исключены из анализа.",
            "О.е. — исходная шкала прибора. R.U. — рамановские единицы.",
            "При отсутствии подтверждённого бланка рамановское рассеяние замаскировано.",
            "Подробные причины статусов и настройки прибора приведены в сводке CSV.",
        ]
    ):
        ax.text(0.02, 0.71 - i * 0.06, line, fontsize=11)
    with PdfPages(
        target, metadata={"Title": "Контроль спектров Cary Eclipse", "CreationDate": None, "ModDate": None}
    ) as pdf:
        pdf.savefig(title)
        for row in rows:
            raw = raw_grid(project.load_raw(row))
            matrix = project.load_processed(row)
            status = json.loads(row["qc"])["status"]
            pdf.savefig(measurement_figure(raw, matrix, row["filename"], status, palette=palette))
