from __future__ import annotations

import sqlite3
from collections.abc import Callable
from functools import partial

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure
from PySide6.QtWidgets import QHBoxLayout, QInputDialog, QLabel, QMessageBox, QTabWidget, QVBoxLayout, QWidget

from eemlab.chemometrics.quantitative import Prediction
from eemlab.services import file_exchange
from eemlab.services.batch_analysis import analyze_batch
from eemlab.services.laboratory import Laboratory
from eemlab.ui.journal import ResultJournal
from eemlab.ui.measurement_list import MeasurementSelector
from eemlab.ui.widgets import button, menu_button, open_path, save_path
from eemlab.ui.workers import project_task
from eemlab.visualization import spectra as plots


class AnalysisPage(QWidget):
    def __init__(self, lab: Laboratory, selector: MeasurementSelector, colors: Callable[[], str | None]) -> None:
        super().__init__()
        self.lab = lab
        self.selector = selector
        self.colors = colors
        self.analysis: Prediction | None = None
        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        button(actions, "Анализ по эталонам…", self.quantitative)
        menu_button(
            actions,
            "Обмен файлами",
            {
                "Анализ из файла калибровки…": lambda: self.quantitative(external=True),
                "Зафиксировать прогнозы…": lambda: self.blind_exchange("freeze"),
                "Сверить с ключом…": lambda: self.blind_exchange("score"),
            },
        )
        actions.addStretch()
        self.analysis_tabs = QTabWidget()
        layout.addWidget(self.analysis_tabs, 1)
        maps = QWidget()
        self.quantitative_log = ResultJournal(lab, "quantitative")
        self.blind_log = ResultJournal(lab, "blind")
        self.analysis_tabs.addTab(maps, "Карты результата")
        self.analysis_tabs.addTab(self.quantitative_log, "Количественные расчёты")
        self.analysis_tabs.addTab(self.blind_log, "Слепые опыты")

        graph = QVBoxLayout(maps)
        self.analysis_info = QLabel("Выберите замер и запустите анализ по эталонам.")
        self.analysis_info.setWordWrap(True)
        graph.addWidget(self.analysis_info)
        self.analysis_figure = Figure(layout="constrained")
        self.analysis_canvas = FigureCanvasQTAgg(self.analysis_figure)
        graph.addWidget(self.analysis_canvas, 1)
        graph.addWidget(NavigationToolbar2QT(self.analysis_canvas, maps))
        self.selector.selection_changed.connect(self.selection_changed)

    def refresh(self) -> None:
        self.quantitative_log.refresh()
        self.blind_log.refresh()

    def selection_changed(self) -> None:
        self.analysis = None
        self.analysis_figure.clear()
        self.analysis_canvas.draw_idle()
        self.analysis_info.setText("Выберите замер и запустите анализ по эталонам.")

    def render(self) -> None:
        if self.analysis is not None:
            plots.prediction_figure(self.analysis, figure=self.analysis_figure, palette=self.colors())
            self.analysis_canvas.draw_idle()

    def quantitative(self, *, external: bool = False) -> None:
        rows = self.selector.selection()
        if not rows or (external and len(rows) != 1):
            message = "Выберите один замер для анализа из файла." if external else "Выберите замеры."
            QMessageBox.information(self, "Анализ по эталонам", message)
            return
        measurement = rows[0]["id"]
        try:
            if external:
                target = open_path(self, "Файл калибровки", "npz")
                if target is None:
                    return
                calibration = self.lab.approved_file_id(target)
            else:
                models = self.lab.calibrations(approved_only=True)
                if not models:
                    QMessageBox.information(
                        self,
                        "Анализ по эталонам",
                        "В журнале нет допущенных калибровок. Создайте и проверьте калибровку.",
                    )
                    return
                names = {f"{entry['id']} · {entry['name']}": entry["id"] for entry in models}
                target, ok = QInputDialog.getItem(self, "Калибровка", "Версия", list(names), editable=False)
                if not ok:
                    return
                calibration = names[target]
            if len(rows) > 1:
                self.quantitative_batch(calibration, [row["id"] for row in rows])
                return
            run = project_task(
                self,
                "Анализ по эталонам",
                self.lab.project.path,
                lambda project, progress: Laboratory(project).analyze(calibration, measurement),
            )
        except (ValueError, OSError, KeyError, RuntimeError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Анализ по эталонам", str(error))
            return
        self.quantitative_log.refresh()
        model, result, prediction = run.calibration, run.result, run.prediction
        if prediction is None:
            self.selection_changed()
            self.analysis_info.setText(result["refusal"])
            self.analysis_tabs.setCurrentIndex(0)
            QMessageBox.information(self, "Расчёт недоступен", result["refusal"])
            return
        labels = {
            "below_lod": "ниже LOD",
            "below_calibration": "ниже диапазона",
            "above_calibration": "выше диапазона",
            "unavailable": "не рассчитано",
        }
        lines = []
        for name in model.names:
            values = []
            for method in ("roi", "nnls"):
                entry = result[method][name]
                flag = labels[entry["status"]] if entry["status"] in labels else f"{entry['mg_l']:.3g} мг/л"
                bounds = result["nnls_intervals_mg_l"][name]
                if method == "nnls" and entry["status"] == "detected" and bounds[0] is not None:
                    flag += f" (95%: {bounds[0]:.3g}–{bounds[1]:.3g})"
                values.append(f"{method.upper()}: {flag}")
            lines.append(f"{name} · " + " · ".join(values))
        for group in result.get("similar_reference_groups", []):
            lines.append(" + ".join(group["substances"]) + f" · сумма NNLS {group['combined_mg_l']:.3g} мг/л")
        self.analysis_info.setText("\n".join(lines + result["warnings"]))
        self.analysis = prediction
        self.render()
        self.analysis_tabs.setCurrentIndex(0)

    def quantitative_batch(self, calibration_id: int, identifiers: list[int]) -> None:
        batch = project_task(
            self,
            "Пакетный анализ",
            self.lab.project.path,
            partial(analyze_batch, calibration_id=calibration_id, identifiers=identifiers),
            total=len(identifiers),
        )
        summary = (
            f"Результатов: {batch.complete} · отказов по качеству: {batch.refused} · ошибок: {len(batch.errors)}.\n"
            "Сохранённые результаты и причины отказов доступны в лабораторном журнале."
        )
        QMessageBox.information(self, "Пакетный анализ", "\n".join([summary, *batch.errors]))
        if batch.complete or batch.refused:
            self.quantitative_log.refresh()
            self.analysis_tabs.setCurrentWidget(self.quantitative_log)
            item = self.quantitative_log.tree.topLevelItem(0)
            if item is not None:
                self.quantitative_log.tree.setCurrentItem(item)

    def blind_exchange(self, action: str) -> None:
        title, inputs, output_title, suffix = {
            "freeze": (
                "Фиксация прогнозов",
                [("Калибровка", "npz"), ("Коды проб", "json")],
                "Новый протокол прогнозов",
                "json",
            ),
            "score": (
                "Сверка с ключом",
                [("Сохранённый протокол", "json"), ("Ключ с дозами", "json")],
                "Новая сводка сверки",
                "json",
            ),
        }[action]
        first = open_path(self, *inputs[0])
        if first is None:
            return
        second = open_path(self, *inputs[1])
        if second is None:
            return
        target = save_path(self, output_title, suffix)
        if target is None:
            return
        try:
            if action == "freeze":
                predictions = project_task(
                    self,
                    title,
                    self.lab.project.path,
                    lambda project, progress: file_exchange.freeze(project, first, second, target),
                )
                refused = sum("refusal" in entry for entry in predictions.values())
                lines = [f"Проб в протоколе: {len(predictions)}. Отказов: {refused}."]
            else:
                summary = project_task(
                    self,
                    title,
                    self.lab.project.path,
                    lambda project, progress: file_exchange.score(project, first, second, target),
                )
                lines = [
                    f"{method.upper()}: найдено {stats['detected_additions']} из {stats['added']}; "
                    f"пропуски {stats['missed']}, ложные срабатывания {stats['false_positives']}, отказы {stats['refusals']}"
                    for method, stats in summary.items()
                ]
        except (ValueError, OSError, KeyError, TypeError, RuntimeError, sqlite3.Error) as error:
            QMessageBox.warning(self, title, str(error))
            return
        self.blind_log.refresh()
        QMessageBox.information(self, title, "\n".join([*lines, str(target)]))
