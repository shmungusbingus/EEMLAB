from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from eemlab.storage.catalog import Catalog
from eemlab.storage.project import Sample

ROLES = {
    "Проверяемая вода": "EXTERNAL_WATER",
    "Холостая проба": "BLANK",
    "Чистый эталон": "PURE_STD",
    "Лабораторная смесь": "LAB_MIX",
    "Закодированная проба": "BLIND_TEST",
}


class ImportDialog(QDialog):
    def __init__(self, parent, project, count, row=None):
        super().__init__(parent)
        self.setWindowTitle("Параметры замера" if row else "Параметры импорта")
        sample = project.sample_info(row) if row else Sample()
        form = QFormLayout(self)
        self.fields = {}
        for key, label, value in (
            ("session", "Серия", sample.session),
            ("real_date", "Дата съёмки (ГГГГ-ММ-ДД)", sample.real_date),
            ("preparation", "Код бутылки / приготовления", sample.preparation),
            ("code", "Код пробы", sample.code),
            ("base_code", "Код исходной пробы", sample.base_code),
            ("dilution", "Коэффициент разбавления", sample.dilution),
            ("repeat", "Номер повтора", sample.repeat),
            ("notes", "Примечание", sample.notes),
        ):
            self.fields[key] = QLineEdit("" if value is None else str(value))
            form.addRow(label, self.fields[key])
        catalog = Catalog(project)
        series = [entry["id"] for entry in catalog.sessions()]
        completer = QCompleter(series, self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.fields["session"].setCompleter(completer)
        self.role = QComboBox()
        for name, value in ROLES.items():
            self.role.addItem(name, value)
        self.role.setCurrentIndex(self.role.findData(sample.role))
        form.addRow("Роль пробы", self.role)
        self.blank = QComboBox()
        self.blank.addItem("Без бланка", None)
        for candidate in project.records():
            if candidate["role"] == "BLANK" and (row is None or row["id"] != candidate["id"]):
                self.blank.addItem(f"{candidate['id']} · {candidate['filename']}", candidate["id"])
        if row and row["blank_id"] is not None:
            self.blank.setCurrentIndex(max(0, self.blank.findData(row["blank_id"])))
        last_series = sample.session
        automatic_date = ""
        automatic_blank = None

        def suggest_blank():
            nonlocal last_series, automatic_date, automatic_blank
            identifier = self.fields["session"].text().strip()
            if identifier == last_series:
                return
            last_series = identifier
            selected = catalog.session(identifier)
            date_field = self.fields["real_date"]
            if date_field.text() in ("", automatic_date):
                automatic_date = (selected["real_date"] or "") if selected else ""
                date_field.setText(automatic_date)
            if self.blank.currentData() in (None, automatic_blank):
                automatic_blank = (
                    selected["blank_measurement_id"] if selected and self.role.currentData() != "BLANK" else None
                )
                self.blank.setCurrentIndex(max(0, self.blank.findData(automatic_blank)))

        def clear_default_blank():
            if self.role.currentData() == "BLANK" and self.blank.currentData() == automatic_blank:
                self.blank.setCurrentIndex(0)

        self.fields["session"].editingFinished.connect(suggest_blank)
        self.role.currentIndexChanged.connect(clear_default_blank)
        form.addRow("Подтверждённый бланк", self.blank)
        self.absorbance = None
        self.reprocess = QCheckBox("Применить текущую сетку и сглаживание проекта")
        if row is not None:
            form.addRow(self.reprocess)
        self.absorbance_label = QLabel(
            "Сохранён в проекте" if row and json.loads(row["processing"]).get("absorbance_digest") else "—"
        )
        if count == 1:
            optical = QHBoxLayout()
            optical.addWidget(self.absorbance_label)
            choose = QPushButton("Выбрать файл…")
            choose.clicked.connect(self.choose_absorbance)
            optical.addWidget(choose)
            form.addRow("Спектр поглощения", optical)
        if count > 1:
            form.addRow(QLabel("Параметры применятся ко всем выбранным файлам."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Сохранить" if row else "Импортировать")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def choose_absorbance(self):
        path, _ = QFileDialog.getOpenFileName(self, "Спектр поглощения", filter="Таблицы (*.csv *.txt *.tsv)")
        if path:
            self.absorbance = Path(path)
            self.absorbance_label.setText(self.absorbance.name)

    def accept(self):
        try:
            values = {key: field.text().strip() for key, field in self.fields.items()}
            self.sample = Sample(
                values["session"] or None,
                values["real_date"] or None,
                values["preparation"] or None,
                self.role.currentData(),
                float(values["dilution"].replace(",", ".")),
                int(values["repeat"]),
                values["code"] or None,
                values["base_code"] or None,
                values["notes"],
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Параметры импорта", str(exc))
            return
        super().accept()


class ArchiveDialog(QDialog):
    def __init__(self, parent, project):
        super().__init__(parent)
        self.project = project
        self.setWindowTitle("Архив замеров")
        self.resize(880, 490)
        layout = QVBoxLayout(self)
        self.status = QLabel()
        layout.addWidget(self.status)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels(["Замер", "Серия", "Проба", "В архиве с (UTC)"])
        self.tree.setColumnWidth(0, 360)
        self.tree.setColumnWidth(1, 120)
        self.tree.setColumnWidth(2, 140)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        layout.addWidget(self.tree, 1)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.restore_button = QPushButton("Восстановить выбранные")
        self.restore_button.clicked.connect(self.restore)
        self.tree.itemSelectionChanged.connect(
            lambda: self.restore_button.setEnabled(bool(self.tree.selectedItems()))
        )
        actions.addWidget(self.restore_button)
        actions.addStretch()
        close = QPushButton("Закрыть")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        self.refresh()

    def refresh(self):
        rows = self.project.records(archived=True)
        self.tree.clear()
        for row in rows:
            sample = self.project.sample_info(row)
            item = QTreeWidgetItem(
                [f"{row['id']} · {row['filename']}", sample.session or "—", sample.code or "—", row["archived_at"]]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, row["id"])
            self.tree.addTopLevelItem(item)
        self.restore_button.setEnabled(False)
        self.status.setText(f"Замеров в архиве: {len(rows)}" if rows else "Архив пуст.")

    def restore(self):
        ids = [item.data(0, Qt.ItemDataRole.UserRole) for item in self.tree.selectedItems()]
        try:
            self.project.restore_measurements(ids)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Восстановление замеров", str(exc))
            return
        self.refresh()
