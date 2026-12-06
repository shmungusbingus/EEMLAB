from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from eemlab.storage.catalog import Catalog


def _value(text):
    return float(text.replace(",", ".")) if text.strip() else None


class Editor(QDialog):
    def __init__(self, parent, title, fields, save):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(540, 230)
        self.inputs = {}
        self.save_data = save
        form = QFormLayout(self)
        for key, label, value, options in fields:
            if options is None:
                widget = QLineEdit("" if value is None else str(value))
            else:
                widget = QComboBox()
                for text, extra in options:
                    widget.addItem(text, extra)
                widget.setCurrentIndex(max(0, widget.findData(value)))
            self.inputs[key] = widget
            form.addRow(label, widget)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

    def accept(self):
        values = {
            key: (widget.currentData() if isinstance(widget, QComboBox) else widget.text().strip())
            for key, widget in self.inputs.items()
        }
        try:
            self.save_data(values)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        super().accept()


class CatalogDialog(QDialog):
    def __init__(self, parent, project):
        super().__init__(parent)
        self.project = project
        self.catalog = Catalog(project)
        self.setWindowTitle("Справочники проекта")
        self.resize(960, 600)
        page = QVBoxLayout(self)
        tabs = QTabWidget()
        page.addWidget(tabs)
        self.views = {}
        self.rows = {}
        for key, title, columns in (
            ("substance", "Вещества", ("Название", "Категория", "Единицы", "Ex", "Em", "Примечание")),
            (
                "session",
                "Серии",
                ("Код", "Название", "Дата", "Ответственный", "Бланк", "Площадь Рамана", "Примечание"),
            ),
            ("preparation", "Источники и приготовления", ("Код", "Тип", "Название или марка", "Примечание")),
            ("sample", "Пробы и состав", ("Приготовление", "Проба", "Роль", "Исходная", "Разведение", "Примечание")),
        ):
            tab = QWidget()
            layout = QVBoxLayout(tab)
            tabs.addTab(tab, title)
            tree = QTreeWidget()
            tree.setHeaderLabels(columns)
            tree.setRootIsDecorated(False)
            tree.setColumnWidth(0, 170)
            layout.addWidget(tree)
            actions = QHBoxLayout()
            layout.addLayout(actions)
            self.views[key] = tree
            tree.itemDoubleClicked.connect(lambda _item, _column, key=key: self.edit(key))
            if key != "sample":
                add = QPushButton("Добавить…")
                add.clicked.connect(lambda _checked=False, key=key: self.edit(key, create=True))
                actions.addWidget(add)
            edit = QPushButton("Изменить…" if key != "sample" else "Примечание к пробе…")
            edit.clicked.connect(lambda _checked=False, key=key: self.edit(key))
            actions.addWidget(edit)
            actions.addStretch()
            if key == "sample":
                composition = QPushButton("Известный состав…")
                composition.clicked.connect(self.open_composition)
                actions.addWidget(composition)
                layout.addWidget(QLabel("Пробы создаются при импорте или разметке замера."))
        self.refresh()

    def refresh(self):
        for key, rows, columns, identifier in (
            (
                "substance",
                self.catalog.substances(),
                ("name", "category", "unit_default", "peak_ex_hint", "peak_em_hint", "notes"),
                "id",
            ),
            (
                "session",
                self.catalog.sessions(),
                ("id", "name", "real_date", "operator", "blank_measurement_id", "raman_area", "notes"),
                "id",
            ),
            ("preparation", self.catalog.preparations(), ("code", "origin_type", "brand_name", "notes"), "code"),
            (
                "sample",
                self.catalog.samples(),
                ("prep_code", "code", "role", "base_code", "dilution_factor", "notes"),
                "id",
            ),
        ):
            tree = self.views[key]
            active = tree.currentItem()
            previous = active.data(0, Qt.ItemDataRole.UserRole) if active else None
            self.rows[key] = {row[identifier]: dict(row) for row in rows}
            tree.clear()
            for row in rows:
                item = QTreeWidgetItem(["—" if row[column] is None else str(row[column]) for column in columns])
                item.setData(0, Qt.ItemDataRole.UserRole, row[identifier])
                tree.addTopLevelItem(item)
                if row[identifier] == previous:
                    tree.setCurrentItem(item)

    def selected(self, key):
        item = self.views[key].currentItem()
        return self.rows[key].get(item.data(0, Qt.ItemDataRole.UserRole)) if item else None

    def edit(self, key, *, create=False):
        row = {} if create else self.selected(key)
        if row is None:
            QMessageBox.information(self, "Справочники проекта", "Выберите запись.")
            return

        def fields(definitions):
            return [(key, title, row.get(key), None) for key, title in definitions]

        if key == "substance":
            title = "Вещество"
            items = fields(
                (
                    ("name", "Название"),
                    ("category", "Категория"),
                    ("unit_default", "Единица по умолчанию"),
                    ("peak_ex_hint", "Ориентир Ex, нм"),
                    ("peak_em_hint", "Ориентир Em, нм"),
                    ("notes", "Примечание"),
                )
            )

            def save(values):
                self.catalog.save_substance(
                    values["name"],
                    values["category"],
                    values["unit_default"],
                    _value(values["peak_ex_hint"]),
                    _value(values["peak_em_hint"]),
                    values["notes"],
                    identifier=row.get("id"),
                )
        elif key == "session":
            title = "Паспорт серии"
            items = fields(
                (
                    ("name", "Название"),
                    ("real_date", "Дата (ГГГГ-ММ-ДД)"),
                    ("operator", "Ответственный"),
                    ("notes", "Примечание"),
                )
            )
            if create:
                items.insert(0, ("id", "Код серии", "", None))
            else:
                options = [("Без бланка по умолчанию", None)]
                options.extend(
                    (f"{m['id']} · {m['filename']}", m["id"])
                    for m in self.project.records()
                    if m["role"] == "BLANK"
                    and m["session_id"] == row["id"]
                    and json.loads(m["qc"])["status"] != "REJECT"
                )
                items.append(("blank_measurement_id", "Бланк по умолчанию", row["blank_measurement_id"], options))

            def save(values):
                self.catalog.save_session(
                    row.get("id") or values["id"],
                    values["name"],
                    values["real_date"],
                    values["operator"],
                    values["notes"],
                    values.get("blank_measurement_id"),
                    create=create,
                )
        elif key == "preparation":
            title = "Паспорт источника или приготовления"
            items = fields(
                (("origin_type", "Тип источника"), ("brand_name", "Название или марка"), ("notes", "Примечание"))
            )
            if create:
                items.insert(0, ("code", "Код", "", None))

            def save(values):
                self.catalog.save_preparation(
                    row.get("code") or values["code"],
                    values["origin_type"],
                    values["brand_name"],
                    values["notes"],
                    create=create,
                )
        else:
            title = "Примечание к пробе"
            items = fields((("notes", "Примечание"),))

            def save(values):
                self.catalog.save_sample_notes(row["id"], values["notes"])

        if Editor(self, title, items, save).exec():
            self.refresh()

    def open_composition(self):
        sample = self.selected("sample")
        if sample is None:
            QMessageBox.information(self, "Состав пробы", "Выберите пробу.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Известный состав · {sample['prep_code']} / {sample['code']}")
        dialog.resize(640, 450)
        layout = QVBoxLayout(dialog)
        tree = QTreeWidget()
        tree.setHeaderLabels(["Вещество", "Концентрация", "Единица", "Источник"])
        tree.setColumnWidth(0, 210)
        layout.addWidget(tree)

        def refresh():
            tree.clear()
            for row in self.catalog.composition(sample["id"]):
                tree.addTopLevelItem(
                    QTreeWidgetItem(
                        [
                            row["name"],
                            f"{row['added_concentration']:g}",
                            row["unit"],
                            row["run_name"] or "Известный состав",
                        ]
                    )
                )

        def add():
            options = [(row["name"], row["id"]) for row in self.catalog.substances()]
            if not options:
                QMessageBox.information(dialog, "Состав пробы", "Сначала добавьте вещество в справочник.")
                return

            def save(values):
                concentration = _value(values["concentration"])
                if concentration is None:
                    raise ValueError("Укажите концентрацию")
                self.catalog.record_known_dose(sample["id"], values["substance"], concentration, values["unit"])

            if Editor(
                dialog,
                "Записать концентрацию",
                [
                    ("substance", "Вещество", options[0][1], options),
                    ("concentration", "Концентрация", "", None),
                    ("unit", "Единица", "мг/л", None),
                ],
                save,
            ).exec():
                refresh()

        if sample["is_blind_encoded"]:
            layout.addWidget(QLabel("Для слепой пробы состав появляется только после сверки с ключом."))
        else:
            button = QPushButton("Добавить или обновить концентрацию…")
            button.clicked.connect(add)
            layout.addWidget(button)
        refresh()
        dialog.exec()
