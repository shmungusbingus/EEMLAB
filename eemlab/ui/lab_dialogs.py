from __future__ import annotations

import json
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from eemlab.services.laboratory import Laboratory
from eemlab.storage.catalog import Catalog
from eemlab.ui.widgets import button
from eemlab.ui.workers import project_task


def _combo(entries):
    combo = QComboBox()
    for title, value in entries:
        combo.addItem(title, value)
    return combo


def _read_number(text):
    return float(text.strip().replace(",", "."))


def _measurement_label(row):
    return f"{row['id']} · {row['filename']}"


def _buttons(layout, dialog, accept):
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)


def _line(table, row, column):
    cell = table.item(row, column)
    return cell.text().strip() if cell else ""


def _number_table(titles):
    table = QTableWidget(0, len(titles))
    table.setHorizontalHeaderLabels(titles)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return table


class SubstanceDialog(QDialog):
    def __init__(self, parent, standards, names=()):
        super().__init__(parent)
        self.setWindowTitle("Вещество и концентрационный ряд")
        self.resize(810, 480)
        page = QVBoxLayout(self)
        self.name = QLineEdit()
        suggestions = QCompleter(list(names), self)
        suggestions.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.name.setCompleter(suggestions)
        form = QFormLayout()
        form.addRow("Вещество", self.name)
        fields = QHBoxLayout()
        self.bounds = []
        for label in ("Ex мин", "Ex макс", "Em мин", "Em макс"):
            fields.addWidget(QLabel(label))
            field = QLineEdit()
            fields.addWidget(field)
            self.bounds.append(field)
        form.addRow("Окно ROI, нм", fields)
        page.addLayout(form)
        self.table = _number_table(("Эталонный замер", "Концентрация, мг/л"))
        page.addWidget(self.table)
        self.standards = standards
        for _ in range(4):
            self.add_standard()
        button(page, "Добавить точку", self.add_standard)
        page.addWidget(QLabel("Выберите минимум четыре разных ненулевых концентрации."))
        _buttons(page, self, self.accept)

    def add_standard(self):
        index = self.table.rowCount()
        self.table.insertRow(index)
        choices = [("Выберите замер", None), *((_measurement_label(row), row["id"]) for row in self.standards)]
        self.table.setCellWidget(index, 0, _combo(choices))

    def accept(self):
        try:
            self.title = self.name.text().strip()
            if not self.title:
                raise ValueError("Укажите название вещества")
            roi = [_read_number(field.text()) for field in self.bounds]
            standards = []
            for i in range(self.table.rowCount()):
                combo = self.table.cellWidget(i, 0)
                text = _line(self.table, i, 1)
                if combo.currentData() is None and not text:
                    continue
                if combo.currentData() is None or not text:
                    raise ValueError(f"В строке {i + 1} нужен замер и концентрация")
                standards.append({"id": combo.currentData(), "mg_l": _read_number(text)})
            if len(standards) < 4:
                raise ValueError("Добавьте не менее четырёх точек калибровки")
            self.definition = {"roi": roi, "standards": standards}
        except ValueError as exc:
            QMessageBox.warning(self, "Калибровочный ряд", str(exc))
            return
        super().accept()


class CalibrationDialog(QDialog):
    def __init__(self, parent, lab):
        super().__init__(parent)
        self.setWindowTitle("Новая калибровка")
        self.resize(780, 560)
        self.lab = lab
        self.substances = {}
        page = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit()
        form.addRow("Название", self.name)
        self.grid = {}
        for axis in ("Ex", "Em"):
            field = QLineEdit()
            field.setPlaceholderText("начало конец шаг")
            form.addRow(f"Сетка {axis}, нм (необязательно)", field)
            self.grid[axis.lower()] = field
        page.addLayout(form)
        page.addWidget(QLabel("Контрольные бланки с вычитанием отдельного бланка. Выберите несколько строк."))
        self.blanks = QTreeWidget()
        self.blanks.setHeaderLabels(["Замер", "Приготовление"])
        self.blanks.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        page.addWidget(self.blanks)
        processed = [
            row for row in lab.project.records() if row["blank_id"] and json.loads(row["qc"])["status"] != "REJECT"
        ]
        for row in processed:
            if row["role"] == "BLANK":
                item = QTreeWidgetItem([_measurement_label(row), row["prep_code"] or "—"])
                item.setData(0, Qt.ItemDataRole.UserRole, row["id"])
                self.blanks.addTopLevelItem(item)
        self.standards = [row for row in processed if row["role"] == "PURE_STD"]
        self.series = QTreeWidget()
        self.series.setHeaderLabels(["Вещество", "Точек", "ROI, нм"])
        page.addWidget(self.series)
        actions = QHBoxLayout()
        page.addLayout(actions)
        button(actions, "Добавить вещество…", self.add_substance)
        button(actions, "Убрать выбранную строку", self.remove_substance)
        _buttons(page, self, self.accept)

    def add_substance(self):
        if not self.standards:
            QMessageBox.information(self, "Эталоны", "Импортируйте чистые эталоны с вычтенным бланком.")
            return
        dialog = SubstanceDialog(
            self, self.standards, [row["name"] for row in Catalog(self.lab.project).substances()]
        )
        if not dialog.exec():
            return
        if dialog.title in self.substances:
            QMessageBox.warning(self, "Эталоны", "Вещество уже добавлено. Уберите прежнюю строку перед заменой.")
            return
        self.substances[dialog.title] = dialog.definition
        self.series.addTopLevelItem(
            QTreeWidgetItem(
                [
                    dialog.title,
                    str(len(dialog.definition["standards"])),
                    " / ".join(f"{bound:g}" for bound in dialog.definition["roi"]),
                ]
            )
        )

    def remove_substance(self):
        for item in self.series.selectedItems():
            self.substances.pop(item.text(0), None)
            self.series.takeTopLevelItem(self.series.indexOfTopLevelItem(item))

    def accept(self):
        data = {
            "blank_controls": [item.data(0, Qt.ItemDataRole.UserRole) for item in self.blanks.selectedItems()],
            "substances": self.substances,
        }
        try:
            if any(field.text().strip() for field in self.grid.values()):
                grids = {}
                for axis, field in self.grid.items():
                    points = field.text().split()
                    if len(points) != 3:
                        raise ValueError("Укажите начало, конец и шаг обеих осей или оставьте сетку пустой")
                    grids[axis] = dict(zip(("start", "stop", "step"), map(_read_number, points)))
                data["grid"] = grids
            name = self.name.text()
            self.identifier = project_task(
                self,
                "Калибровка",
                self.lab.project.path,
                lambda project, progress: Laboratory(project).save_calibration(name, data),
            )
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Калибровка", str(exc))
            return
        super().accept()


class FreezeDialog(QDialog):
    def __init__(self, parent, lab):
        super().__init__(parent)
        self.setWindowTitle("Зафиксировать слепые прогнозы")
        self.resize(820, 530)
        self.lab = lab
        page = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit()
        form.addRow("Название опыта", self.name)
        self.model = _combo(
            [(f"{row['id']} · {row['name']}", row["id"]) for row in lab.calibrations(approved_only=True)]
        )
        form.addRow("Допущенная калибровка", self.model)
        page.addLayout(form)
        page.addWidget(QLabel("Отметьте один замер на каждую закодированную пробу."))
        self.table = _number_table(("Замер", "Бутылка / приготовление", "Код в опыте"))
        page.addWidget(self.table)
        for row in lab.project.records():
            if row["role"] != "BLIND_TEST" or row["sample_id"] is None:
                continue
            index = self.table.rowCount()
            self.table.insertRow(index)
            item = QTableWidgetItem(_measurement_label(row))
            item.setData(Qt.ItemDataRole.UserRole, row["id"])
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.table.setItem(index, 0, item)
            prep = QTableWidgetItem(row["prep_code"])
            prep.setFlags(prep.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(index, 1, prep)
            self.table.setItem(index, 2, QTableWidgetItem(lab.project.sample_info(row).code))
        _buttons(page, self, self.accept)

    def accept(self):
        try:
            if self.model.currentData() is None:
                raise ValueError("В журнале нет допущенной калибровки")
            codes = {}
            for i in range(self.table.rowCount()):
                item = self.table.item(i, 0)
                if item.checkState() != Qt.CheckState.Checked:
                    continue
                code = _line(self.table, i, 2)
                if not code or code in codes:
                    raise ValueError("У каждого выбранного замера должен быть свой код опыта")
                codes[code] = item.data(Qt.ItemDataRole.UserRole)
            if not codes:
                raise ValueError("Отметьте замеры для слепого опыта")
            name, calibration = self.name.text(), self.model.currentData()
            self.identifier = project_task(
                self,
                "Слепой опыт",
                self.lab.project.path,
                lambda project, progress: Laboratory(project).freeze(name, calibration, codes),
            )
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Слепой опыт", str(exc))
            return
        super().accept()


class ScoreDialog(QDialog):
    def __init__(self, parent, lab, run):
        super().__init__(parent)
        self.setWindowTitle(f"Раскрытие доз · {run['name']}")
        self.resize(860, 460)
        self.lab = lab
        self.run = run
        payload = json.loads(run["protocol"])
        self.codes = [("Выберите пробу", None), *((code, code) for code in payload["predictions"])]
        self.names = payload["substances"]
        page = QVBoxLayout(self)
        page.addWidget(QLabel("Впишите добавленную дозу в мг/л. Пустая ячейка означает нулевую добавку."))
        self.table = _number_table(("Проба с добавкой или контроль", "Исходная проба", *self.names))
        page.addWidget(self.table)
        button(page, "Добавить пару", self.add_pair)
        self.add_pair()
        _buttons(page, self, self.accept)

    def add_pair(self):
        i = self.table.rowCount()
        self.table.insertRow(i)
        self.table.setCellWidget(i, 0, _combo(self.codes))
        self.table.setCellWidget(i, 1, _combo(self.codes))

    def accept(self):
        try:
            pairs = []
            for i in range(self.table.rowCount()):
                sample = self.table.cellWidget(i, 0).currentData()
                base = self.table.cellWidget(i, 1).currentData()
                values = {
                    name: _read_number(text)
                    for j, name in enumerate(self.names, 2)
                    if (text := _line(self.table, i, j))
                }
                if sample is None and base is None and not values:
                    continue
                if sample is None or base is None:
                    raise ValueError(f"В строке {i + 1} выберите обе пробы")
                pairs.append({"sample": sample, "base": base, "added_mg_l": values})
            if not pairs:
                raise ValueError("Добавьте минимум одну пару")
            answer = QMessageBox.question(
                self,
                "Сохранить раскрытие?",
                "Ключ и отчёт сохранятся в журнале этого опыта. Для другой сверки понадобится новый опыт.",
                defaultButton=QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            identifier = self.run["id"]
            project_task(
                self,
                "Сверка с ключом",
                self.lab.project.path,
                lambda project, progress: Laboratory(project).score(identifier, {"pairs": pairs}),
            )
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Сверка с ключом", str(exc))
            return
        super().accept()
