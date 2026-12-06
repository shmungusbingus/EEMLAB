from __future__ import annotations

import json
import unicodedata
from collections import Counter
from sqlite3 import Row

from PySide6.QtCore import QCollator, QLocale, QObject, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from eemlab.storage.project import Project
from eemlab.ui.widgets import button


def _search_key(value):
    return unicodedata.normalize("NFC", value or "").casefold()


class MeasurementItem(QTreeWidgetItem):
    def __init__(self, row, qc, duplicate):
        super().__init__([row["filename"] + (" ↔" if duplicate else ""), qc])
        self.filename = unicodedata.normalize("NFC", row["filename"])
        self.series = row["session_id"] or ""
        self.sample_key = _search_key(row["sample_code"])
        self.filename_key = _search_key(self.filename)
        self.setData(0, Qt.ItemDataRole.UserRole, row["id"])
        self.setToolTip(0, row["filename"])
        if qc != "OK":
            self.setForeground(1, QColor("#935200" if qc == "WARN" else "#a52439"))

    def __lt__(self, other):
        tree = self.treeWidget()
        if tree.sortColumn() != 0:
            return super().__lt__(other)
        order = tree.filename_collator.compare(self.filename, other.filename)
        if order:
            return order < 0
        return self.data(0, Qt.ItemDataRole.UserRole) < other.data(0, Qt.ItemDataRole.UserRole)


class MeasurementSelector(QObject):
    changed = Signal()
    selection_changed = Signal()

    def __init__(self, project: Project, parent: QWidget) -> None:
        super().__init__(parent)
        self.project = project
        self.visible_count = 0
        self.controls = QWidget(parent)
        filters = QHBoxLayout(self.controls)
        filters.setContentsMargins(0, 0, 0, 0)
        self.filename_search = QLineEdit()
        self.filename_search.setPlaceholderText("Поиск по имени файла")
        self.filename_search.setAccessibleName("Поиск по имени файла")
        self.filename_search.setClearButtonEnabled(True)
        filters.addWidget(self.filename_search, 2)
        filters.addWidget(QLabel("Серия"))
        self.series_filter = QComboBox()
        self.series_filter.setAccessibleName("Фильтр по серии")
        filters.addWidget(self.series_filter)
        self.sample_search = QLineEdit()
        self.sample_search.setPlaceholderText("Код пробы")
        self.sample_search.setAccessibleName("Поиск по коду пробы")
        self.sample_search.setClearButtonEnabled(True)
        filters.addWidget(self.sample_search, 1)
        filters.addWidget(QLabel("QC"))
        self.qc_filter = QComboBox()
        self.qc_filter.setAccessibleName("Фильтр по статусу QC")
        self.qc_filter.addItems(["Все", "OK", "WARN", "REJECT"])
        filters.addWidget(self.qc_filter)
        button(filters, "Сбросить", self.reset_filters)
        self.list_count = QLabel()
        filters.addWidget(self.list_count)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Замер", "QC"])
        self.tree.setColumnWidth(0, 255)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setRootIsDecorated(False)
        self.tree.filename_collator = QCollator(QLocale("ru_RU"))
        self.tree.filename_collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.tree.filename_collator.setNumericMode(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.tree.headerItem().setToolTip(0, "Нажмите для изменения порядка сортировки имён")
        self.tree.itemSelectionChanged.connect(self.selection_changed.emit)
        self.filename_search.textChanged.connect(self.apply_filters)
        self.series_filter.currentIndexChanged.connect(self.apply_filters)
        self.sample_search.textChanged.connect(self.apply_filters)
        self.qc_filter.currentIndexChanged.connect(self.apply_filters)

    def selection(self) -> list[Row]:
        return [
            self.project.get(item.data(0, Qt.ItemDataRole.UserRole))
            for item in self.tree.selectedItems()
            if not item.isHidden()
        ]

    def refresh(self):
        retained = {row["id"] for row in self.selection()}
        self.tree.blockSignals(True)
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        rows = self.project.records()
        count = Counter(row["digest"] for row in rows)
        for row in rows:
            qc = json.loads(row["qc"])["status"]
            item = MeasurementItem(row, qc, count[row["digest"]] > 1)
            self.tree.addTopLevelItem(item)
            item.setSelected(row["id"] in retained)
        self.tree.setSortingEnabled(True)
        self.tree.blockSignals(False)
        current_series = self.series_filter.currentData()
        self.series_filter.blockSignals(True)
        self.series_filter.clear()
        self.series_filter.addItem("Все серии", None)
        if any(not row["session_id"] for row in rows):
            self.series_filter.addItem("Без серии", "")
        for series in sorted({row["session_id"] for row in rows if row["session_id"]}, key=_search_key):
            self.series_filter.addItem(series, series)
        if current_series is not None and self.series_filter.findData(current_series) == -1:
            self.series_filter.addItem(current_series or "Без серии", current_series)
        self.series_filter.setCurrentIndex(max(0, self.series_filter.findData(current_series)))
        self.series_filter.blockSignals(False)
        self.apply_filters(select_first=True)

    def reset_filters(self):
        widgets = (self.filename_search, self.series_filter, self.sample_search, self.qc_filter)
        for widget in widgets:
            widget.blockSignals(True)
        self.filename_search.clear()
        self.series_filter.setCurrentIndex(0)
        self.sample_search.clear()
        self.qc_filter.setCurrentIndex(0)
        for widget in widgets:
            widget.blockSignals(False)
        self.apply_filters(select_first=True)

    def apply_filters(self, *_args, select_first=False):
        previous = self.tree.selectedItems()
        filename = _search_key(self.filename_search.text().strip())
        series = self.series_filter.currentData()
        sample = _search_key(self.sample_search.text().strip())
        qc = self.qc_filter.currentText()
        total = self.tree.topLevelItemCount()
        first = None
        visible = 0
        self.tree.blockSignals(True)
        for index in range(total):
            item = self.tree.topLevelItem(index)
            matches = (
                filename in item.filename_key
                and sample in item.sample_key
                and (series is None or item.series == series)
                and (qc == "Все" or item.text(1) == qc)
            )
            if matches:
                visible += 1
                if first is None:
                    first = item
            else:
                item.setSelected(False)
            item.setHidden(not matches)
        if select_first and first is not None and not self.tree.selectedItems():
            first.setSelected(True)
        self.tree.blockSignals(False)
        self.visible_count = visible
        self.list_count.setText(f"Показано {visible} из {total}")
        if select_first or previous != self.tree.selectedItems():
            self.selection_changed.emit()
        else:
            self.changed.emit()
