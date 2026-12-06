from __future__ import annotations

import json
import sqlite3
from typing import Literal

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from eemlab.reports import laboratory as lab_reports
from eemlab.services.laboratory import Laboratory
from eemlab.ui.lab_dialogs import FreezeDialog, ScoreDialog, _measurement_label
from eemlab.ui.widgets import button, save_path
from eemlab.ui.workers import project_task


def fill_tree(tree, records, cells):
    retained = selected_id(tree)
    tree.blockSignals(True)
    tree.clear()
    for row in records:
        item = QTreeWidgetItem(cells(row))
        item.setData(0, Qt.ItemDataRole.UserRole, row["id"])
        tree.addTopLevelItem(item)
        if retained == row["id"]:
            tree.setCurrentItem(item)
    if tree.topLevelItemCount() and tree.currentItem() is None:
        tree.setCurrentItem(tree.topLevelItem(0))
    tree.blockSignals(False)


def selected_id(tree):
    item = tree.currentItem()
    return item.data(0, Qt.ItemDataRole.UserRole) if item else None


def select_id(tree, identifier):
    for i in range(tree.topLevelItemCount()):
        item = tree.topLevelItem(i)
        if item.data(0, Qt.ItemDataRole.UserRole) == identifier:
            tree.setCurrentItem(item)
            return


class ResultJournal(QWidget):
    def __init__(self, lab: Laboratory, kind: Literal["quantitative", "blind"]) -> None:
        super().__init__()
        self.lab = lab
        self.kind = kind
        layout = QVBoxLayout(self)
        blind = kind == "blind"
        actions = QHBoxLayout()
        layout.addLayout(actions)
        if blind:
            button(actions, "Зафиксировать прогнозы…", self.freeze)
            button(actions, "Сверить с ключом…", self.score)
        else:
            button(actions, "Рассчитать замер…", self.analyze)
        actions.addStretch()
        button(actions, "Экспорт Excel…", lambda: self.export("xlsx"))
        button(actions, "Экспорт PDF…", lambda: self.export("pdf"))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Опыт" if blind else "Замер", "Время (UTC)", "Статус"])
        self.tree.setColumnWidth(0, 380)
        layout.addWidget(self.tree, 2)
        self.details = QLabel()
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        self.summary = QTreeWidget()
        self.summary.setHeaderLabels(
            ["Показатель", "ROI", "NNLS"]
            if blind
            else ["Метод", "Вещество", "Оценка, мг/л", "LOD, мг/л", "Интервал 95%, мг/л", "Статус"]
        )
        layout.addWidget(self.summary, 2)
        self.tree.itemSelectionChanged.connect(self.render_report)
        self.refresh()

    def refresh(self) -> None:
        if self.kind == "blind":
            fill_tree(
                self.tree,
                self.lab.blind_runs(),
                lambda row: [
                    f"{row['id']} · {row['name']}",
                    row["created_at"],
                    "Ключ раскрыт" if row["scored_at"] else "Прогнозы зафиксированы",
                ],
            )
        else:
            fill_tree(
                self.tree,
                self.lab.predictions(),
                lambda row: [
                    f"{row['measurement_id']} · {json.loads(row['result'])['filename']}",
                    row["created_at"],
                    "Отказ" if "refusal" in json.loads(row["result"]) else "Сохранён",
                ],
            )
        self.render_report()

    def _active_report(self):
        source = self.lab.blind_runs if self.kind == "blind" else self.lab.predictions
        selected = selected_id(self.tree)
        return next((row for row in source() if row["id"] == selected), None)

    def render_report(self) -> None:
        kind = self.kind
        row = self._active_report()
        details, table = self.details, self.summary
        table.clear()
        if row is None:
            details.setText("В журнале пока нет записей.")
            return
        if row["result"] is None:
            payload = json.loads(row["protocol"])
            details.setText(f"Ключ ещё не раскрыт · Проб: {len(payload['predictions'])}\nSHA-256 {row['digest']}")
            return
        result = json.loads(row["result"])
        details.setText("\n".join(lab_reports.description(kind, result)))
        if kind == "blind":
            keys = result["summary"]["roi"]
            labels = (
                "Внесено",
                "Найдено",
                "Пропуски",
                "Ложные срабатывания",
                "Отказы",
                "Выше диапазона",
                "Дозы ниже LOD",
                "Дозы ниже LOD, найдено",
                "Добавки в смесях",
                "Добавки в смесях, найдено",
                "Средняя абсолютная ошибка, мг/л",
                "Максимальная абсолютная ошибка, мг/л",
                "Малые дозы, средняя ошибка",
                "Малые дозы, максимальная ошибка",
                "Смеси, средняя ошибка",
                "Смеси, максимальная ошибка",
            )
            import_keys = (
                "added",
                "detected_additions",
                "missed",
                "false_positives",
                "refusals",
                "above_calibration",
                "low_dose_count",
                "low_dose_detected",
                "mixture_additions",
                "mixture_detected",
                "mean_absolute_error_mg_l",
                "max_absolute_error_mg_l",
                "low_range_mean_absolute_error_mg_l",
                "low_range_max_absolute_error_mg_l",
                "mixture_mean_absolute_error_mg_l",
                "mixture_max_absolute_error_mg_l",
            )
            table.setColumnWidth(0, 335)
            for label, key in zip(labels, import_keys):
                if key in keys:
                    stats = [result["summary"][method][key] for method in ("roi", "nnls")]
                    table.addTopLevelItem(
                        QTreeWidgetItem([label, *("—" if value is None else f"{value:g}" for value in stats)])
                    )
        else:
            statuses = {
                "detected": "Обнаружено",
                "below_lod": "Ниже LOD",
                "below_calibration": "Ниже диапазона",
                "above_calibration": "Выше диапазона",
                "unavailable": "Не рассчитано",
            }
            for method in ("roi", "nnls"):
                for substance, item in result.get(method, {}).items():
                    status = item["status"]
                    value = "—" if item["mg_l"] is None or status == "below_lod" else f"{item['mg_l']:.4g}"
                    bounds = result.get("nnls_intervals_mg_l", {}).get(substance, (None, None))
                    interval = (
                        f"{bounds[0]:.4g}–{bounds[1]:.4g}"
                        if method == "nnls" and status != "below_lod" and None not in bounds
                        else "—"
                    )
                    table.addTopLevelItem(
                        QTreeWidgetItem(
                            [
                                method.upper(),
                                substance,
                                value,
                                f"{item['lod_mg_l']:.4g}",
                                interval,
                                statuses.get(status, status),
                            ]
                        )
                    )
            for group in result.get("similar_reference_groups", []):
                table.addTopLevelItem(
                    QTreeWidgetItem(
                        [
                            "NNLS",
                            " + ".join(group["substances"]),
                            f"{group['combined_mg_l']:.4g}",
                            "—",
                            "—",
                            "Сумма схожих эталонов",
                        ]
                    )
                )

    def analyze(self):
        models = self.lab.calibrations(approved_only=True)
        measurements = [row for row in self.lab.project.records() if row["blank_id"]]
        if not models or not measurements:
            QMessageBox.information(self, "Расчёт", "Нужны допущенная калибровка и замер с вычтенным бланком.")
            return
        options = {f"{row['id']} · {row['name']}": row["id"] for row in models}
        model, ok = QInputDialog.getItem(self, "Расчёт", "Калибровка", list(options), editable=False)
        if not ok:
            return
        available = {_measurement_label(row): row["id"] for row in measurements}
        measurement, ok = QInputDialog.getItem(self, "Расчёт", "Замер", list(available), editable=False)
        if not ok:
            return
        try:
            calibration_id, measurement_id = options[model], available[measurement]
            run = project_task(
                self,
                "Расчёт",
                self.lab.project.path,
                lambda project, progress: Laboratory(project).analyze(calibration_id, measurement_id),
            )
            identifier = run.identifier
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Расчёт", str(exc))
            return
        self.refresh()
        select_id(self.tree, identifier)

    def freeze(self):
        dialog = FreezeDialog(self, self.lab)
        if dialog.exec():
            self.refresh()
            select_id(self.tree, dialog.identifier)

    def score(self):
        run = self._active_report()
        if run is None:
            return
        if run["scored_at"]:
            QMessageBox.information(self, "Сверка", "Ключ этого опыта уже раскрыт.")
            return
        if ScoreDialog(self, self.lab, run).exec():
            self.refresh()

    def export(self, extension: str) -> None:
        kind = self.kind
        row = self._active_report()
        if row is None or row["result"] is None:
            QMessageBox.information(self, "Экспорт", "Выберите завершённый расчёт.")
            return
        path = save_path(self, "Экспорт", extension)
        if path is None:
            return
        title = row["name"] if kind == "blind" else "Количественный анализ"
        try:
            result = json.loads(row["result"])
            from eemlab.ui.workers import run_task

            run_task(self, "Экспорт", lambda progress: lab_reports.export(path, kind, title, result))
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Экспорт", str(exc))
