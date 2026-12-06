from __future__ import annotations

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from eemlab.chemometrics import indices, parafac
from eemlab.core.constants import ADVISORY_VERSION
from eemlab.io.json_files import write_json
from eemlab.reports import groups as group_reports
from eemlab.services import groups
from eemlab.ui.widgets import save_path
from eemlab.ui.workers import project_task, run_task
from eemlab.visualization import spectra as plots


def _dialog(parent, title, size):
    dialog = QDialog(parent)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.setWindowTitle(title)
    dialog.resize(*size)
    return dialog


def _export_button(dialog, actions, suffix, write, *, label=None):
    def save():
        target = save_path(dialog, "Экспорт", suffix)
        if target:
            try:
                write(target)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(dialog, "Экспорт", str(exc))

    button = QPushButton(label or f"Сохранить {suffix.upper()}…")
    button.clicked.connect(save)
    actions.addWidget(button)


def show_indices(parent, project, rows):
    dialog = _dialog(parent, "Спектральные индексы", (1030, 520))
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel("Значения без бланка ориентировочные. Для недоступных точек указана причина."))
    names = ("Замер", "Показатель", "Значение", "Ex / Em, нм", "Примечание")
    table = QTreeWidget()
    table.setRootIsDecorated(False)
    table.setHeaderLabels(names)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    for i, width in enumerate((265, 150, 100, 100, 330)):
        table.setColumnWidth(i, width)
    layout.addWidget(table)
    identifiers = [row["id"] for row in rows]

    def read_group(worker, progress):
        records = [worker.get(identifier) for identifier in identifiers]
        return group_reports.passport(worker, records), groups.index_table(worker, records)

    try:
        parameters, values = project_task(dialog, "Спектральные индексы", project.path, read_group)
    except (OSError, ValueError, RuntimeError) as error:
        dialog.close()
        QMessageBox.warning(parent, "Спектральные индексы", str(error))
        return None
    for _, filename, _, name, value, unit, ex, em, status in values.itertuples(index=False, name=None):
        display = "—" if value is None else f"{value:.4g}"
        if value is not None and name in indices.PEAK_WINDOWS:
            display += f" {unit}"
        table.addTopLevelItem(
            QTreeWidgetItem(
                [
                    filename,
                    name,
                    display,
                    "" if ex is None else f"{ex:g} / {em:g}",
                    status,
                ]
            )
        )
    actions = QHBoxLayout()
    layout.addLayout(actions)
    actions.addStretch()
    _export_button(dialog, actions, "csv", lambda target: group_reports.export_indices_csv(target, values))
    for suffix in ("xlsx", "pdf"):
        _export_button(
            dialog,
            actions,
            suffix,
            lambda target: run_task(
                dialog,
                "Экспорт",
                lambda progress: group_reports.export_indices(target, parameters, values, ADVISORY_VERSION),
            ),
        )
    dialog.show()
    return dialog


def show_parafac(parent, project, rows, palette, *, analysis_type=None):
    identifiers = [row["id"] for row in rows]

    def compute(worker, progress):
        records = [worker.get(identifier) for identifier in identifiers]
        group = groups.prepare(worker, records, analysis_type=analysis_type)
        return group, group_reports.passport(worker, records), parafac.sweep(group)

    try:
        group, parameters, results = project_task(parent, "Расчёт PARAFAC", project.path, compute)
    except (ValueError, OSError, RuntimeError) as error:
        QMessageBox.information(parent, "PARAFAC", str(error))
        return None
    title = "нормализованная серия (R.U.)" if group.unit == "R.U." else "предварительное разложение (о.е.)"
    dialog = _dialog(parent, f"PARAFAC · {title}", (1100, 810))
    layout = QVBoxLayout(dialog)
    status = QLabel("Расчёт рангов…")
    status.setWordWrap(True)
    layout.addWidget(status)

    def show(results):
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addWidget(QLabel("Число компонентов"))
        ranking = QComboBox()
        ranking.addItems([str(result.rank) for result in results])
        actions.addWidget(ranking)
        actions.addStretch()
        figure = Figure(layout="constrained")
        canvas = FigureCanvasQTAgg(figure)
        layout.addWidget(canvas, 1)

        def render():
            result = results[ranking.currentIndex()]
            scores = result.split_similarity
            if scores is None:
                split = "Split-half: не хватает подтверждённых независимых приготовлений"
            else:
                verdict = "порог пройден" if result.passes_split else "устойчивость не подтверждена"
                split = "Split-half: " + ", ".join(f"{score:.3f}" for score in scores) + f" · {verdict}"
            excluded = f" · Исключено: {len(group.excluded)}" if group.excluded else ""
            iteration = "" if result.factors.converged else " · Достигнут лимит итераций"
            status.setText(
                f"Относительная ошибка по валидным точкам: {result.factors.relative_error:.1%}"
                f" · Замеров: {len(group.ids)}{excluded}{iteration}\n{split}. Веса относительные."
            )
            plots.parafac_figure(group, result, figure=figure, palette=palette)
            canvas.draw_idle()

        _export_button(
            dialog,
            actions,
            "json",
            lambda target: write_json(target, parafac.report(group, results)),
            label="Профили и веса JSON…",
        )

        def table_report(target):
            figures = ()
            if target.suffix.lower() == ".pdf":
                print_figure = Figure(figsize=(11.7, 8.3), layout="constrained")
                figures = (
                    plots.parafac_figure(
                        group, results[ranking.currentIndex()], figure=print_figure, palette=palette
                    ),
                )
            run_task(
                dialog,
                "Экспорт",
                lambda progress: group_reports.export_parafac(
                    target, parameters, group, results, ADVISORY_VERSION, figures=figures
                ),
            )

        for suffix in ("xlsx", "pdf"):
            _export_button(dialog, actions, suffix, table_report)
        ranking.currentIndexChanged.connect(render)
        render()

    show(results)
    dialog.show()
    return dialog
