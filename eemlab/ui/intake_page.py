from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from functools import partial
from pathlib import Path

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from eemlab.core.schemas import ProcessingSettings
from eemlab.preprocessing import raw_grid
from eemlab.services.importing import import_paths
from eemlab.storage.project import Project
from eemlab.ui.measurement_dialogs import ArchiveDialog, ImportDialog
from eemlab.ui.measurement_list import MeasurementSelector
from eemlab.ui.workers import project_task
from eemlab.visualization import spectra as plots

PALETTES = {"Синяя": None, "Viridis": "viridis", "Magma": "magma", "Оттенки серого": "Greys"}
VIEWS = ("Карты и срезы", "Интерполяция для просмотра", "3D")


class IntakePage(QWidget):
    def __init__(self, project: Project, selector: MeasurementSelector, status: Callable[[str, int], None]) -> None:
        super().__init__()
        self.project = project
        self.selector = selector
        self.status = status
        self.view = QComboBox()
        self.view.addItems(VIEWS)
        self.palette = QComboBox()
        self.palette.addItems(list(PALETTES))
        self.log = QCheckBox("Логарифмическая шкала")
        layout = QVBoxLayout(self)
        self.info = QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.figure = Figure(layout="constrained")
        self.canvas = FigureCanvasQTAgg(self.figure)
        layout.addWidget(self.canvas, 1)
        layout.addWidget(NavigationToolbar2QT(self.canvas, self))
        self.selector.changed.connect(self.render)
        self.selector.selection_changed.connect(self.render)
        self.selector.tree.itemDoubleClicked.connect(lambda *_: self.edit_measurement())
        self.selector.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.selector.tree.customContextMenuRequested.connect(self.measurement_menu)
        self.view.currentIndexChanged.connect(self.render)
        self.log.toggled.connect(self.render)
        self.palette.currentIndexChanged.connect(self.render)

    def controls(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(self.view)
        row.addWidget(QLabel("Палитра"))
        row.addWidget(self.palette)
        row.addWidget(self.log)
        row.addWidget(QLabel("Ctrl / ⌘ + щелчок — выбрать несколько замеров"))
        row.addStretch()
        return row

    @property
    def colors(self) -> str | None:
        return PALETTES[self.palette.currentText()]

    def render(self):
        rows = self.selector.selection()
        self.figure.clear()
        options = {"figure": self.figure, "palette": self.colors}
        if len(rows) == 1:
            row = rows[0]
            m, q, p = (json.loads(row[name]) for name in ("metadata", "qc", "processing"))
            details = [
                f"Щели {m['ex_slit'] or '?'}/{m['em_slit'] or '?'} нм · PMT {m['pmt'] or '?'}"
                f" · Серия {row['session_id'] or 'не задана'}",
                f"Точек вне масок ≥ 990: {q['useful_saturated']} · Всего ≥ 990: {q['total_saturated']}",
            ]
            duplicates = self.project.measurements.active_count_for_digest(row["digest"])
            if duplicates > 1:
                details.append(f"В проекте {duplicates} записей с такими же байтами CSV")
            info = self.project.sample_info(row)
            if info.preparation or info.code:
                details.append(
                    f"Бутылка: {info.preparation or '—'} · Проба: {info.code or '—'} · Повтор: {info.repeat}"
                )
            if info.notes:
                details.append(info.notes)
            self.info.setText("\n".join(dict.fromkeys(details + q["messages"] + p["messages"])))
            clean = self.project.load_processed(row)
            if self.view.currentIndex() == 2:
                plots.surface_figure(clean, row["filename"], **options)
            else:
                mode = "filled" if self.view.currentIndex() == 1 else "masked"
                raw = raw_grid(self.project.load_raw(row))
                plots.measurement_figure(
                    raw, clean, row["filename"], q["status"], logarithmic=self.log.isChecked(), view=mode, **options
                )
        elif len(rows) == 2:
            lines = []
            for row in rows:
                m = json.loads(row["metadata"])
                lines.append(f"{row['filename']} · щели {m['ex_slit'] or '?'}/{m['em_slit'] or '?'} нм")
            self.info.setText("\n".join(lines))
            left, right = rows
            plots.comparison_figure(
                self.project.load_processed(left),
                self.project.load_processed(right),
                (left["filename"], right["filename"]),
                logarithmic=self.log.isChecked(),
                **options,
            )
        else:
            if rows:
                message = "Для группового анализа откройте меню «Серии проб»."
            elif self.selector.tree.topLevelItemCount() and self.selector.visible_count == 0:
                message = "По заданным фильтрам замеры не найдены."
            else:
                message = "Импортируйте CSV или выберите замер в списке."
            self.info.setText(message)
        self.canvas.draw_idle()

    def choose_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Выберите CSV", filter="CSV (*.csv)")
        self.import_files([Path(path) for path in files])

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Папка с CSV")
        if folder:
            self.import_files([Path(folder)])

    def import_files(self, paths: list[Path]) -> None:
        files = sorted(
            {
                file
                for path in paths
                for file in (path.rglob("*") if path.is_dir() else [path])
                if file.is_file() and file.suffix.casefold() == ".csv"
            }
        )
        if not files:
            if paths:
                QMessageBox.information(self, "Импорт CSV", "Файлы CSV не найдены.")
            return
        dialog = ImportDialog(self, self.project, len(files))
        if not dialog.exec():
            return
        try:
            result = project_task(
                self,
                "Импорт CSV",
                self.project.path,
                partial(
                    import_paths,
                    files=files,
                    sample=dialog.sample,
                    blank_id=dialog.blank.currentData(),
                    absorbance_path=dialog.absorbance,
                ),
                total=len(files),
            )
        except (ValueError, OSError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Импорт CSV", str(exc))
            return
        self.selector.refresh()
        issues = result.issues
        summary = (
            f"Импорт · Добавлено: {result.added} · Уже было: {result.existing} · Не импортировано: {len(issues)}"
        )
        if result.rejected:
            summary += f" · Из добавленных QC REJECT: {result.rejected}"
        self.status(summary, 0)
        if issues:
            warning = QMessageBox(QMessageBox.Icon.Warning, "Импорт CSV", summary, parent=self)
            warning.setDetailedText("\n".join(issues))
            warning.exec()

    def configure_processing(self):
        settings = self.project.processing_settings()
        dialog = QDialog(self)
        dialog.setWindowTitle("Рабочая сетка и сглаживание")
        form = QFormLayout(dialog)
        inputs = {}
        for key in ("ex", "em"):
            field = QLineEdit()
            field.setPlaceholderText("начало конец шаг")
            if settings.grid is not None:
                axis = getattr(settings.grid, key)
                field.setText(f"{axis.start:g} {axis.stop:g} {axis.step:g}")
            inputs[key] = field
            form.addRow(f"{key.title()}, нм", field)
        radius = QSpinBox()
        radius.setRange(0, 5)
        radius.setValue(settings.smoothing_radius)
        form.addRow("Соседей с каждой стороны по Em", radius)
        hint = QLabel(
            "Пустые поля сохраняют измеренную сетку. Радиус 0 отключает сглаживание. "
            "Настройки применяются к новым замерам и при явной переобработке."
        )
        hint.setWordWrap(True)
        form.addRow(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons)
        buttons.rejected.connect(dialog.reject)

        def save():
            try:
                grid = {}
                if any(field.text().strip() for field in inputs.values()):
                    for key, field in inputs.items():
                        numbers = field.text().replace(",", ".").split()
                        if len(numbers) != 3:
                            raise ValueError("Для каждой оси укажите начало, конец и шаг.")
                        grid[key] = dict(zip(("start", "stop", "step"), map(float, numbers)))
                validated = ProcessingSettings.model_validate(
                    {"grid": grid or None, "smoothing_radius": radius.value()}
                )
                self.project.save_processing_settings(validated)
            except ValueError as exc:
                QMessageBox.warning(dialog, "Настройки обработки", str(exc))
                return
            dialog.accept()

        buttons.accepted.connect(save)
        dialog.exec()

    def edit_measurement(self):
        rows = self.selector.selection()
        if len(rows) != 1:
            QMessageBox.information(self, "Параметры замера", "Выберите один замер.")
            return
        row = rows[0]
        dialog = ImportDialog(self, self.project, 1, row=row)
        if dialog.exec():
            identifier, sample = row["id"], dialog.sample
            blank_id = dialog.blank.currentData()
            absorbance = dialog.absorbance
            reprocess = dialog.reprocess.isChecked()
            try:
                project_task(
                    self,
                    "Обработка замера",
                    self.project.path,
                    lambda project, progress: project.update_measurement(
                        identifier,
                        sample,
                        blank_id=blank_id,
                        absorbance_path=absorbance,
                        apply_current_processing=reprocess,
                    ),
                )
            except (ValueError, OSError, sqlite3.Error) as exc:
                QMessageBox.warning(self, "Параметры замера", str(exc))
            else:
                self.selector.refresh()

    def measurement_menu(self, point):
        item = self.selector.tree.itemAt(point)
        if item is None:
            return
        if not item.isSelected():
            self.selector.tree.clearSelection()
            item.setSelected(True)
        menu = QMenu(self.selector.tree)
        edit = menu.addAction("Изменить параметры замера…", self.edit_measurement)
        edit.setEnabled(len(self.selector.tree.selectedItems()) == 1)
        menu.addAction("Архивировать выбранные…", self.archive_selected)
        menu.exec(self.selector.tree.viewport().mapToGlobal(point))

    def archive_selected(self):
        rows = self.selector.selection()
        if not rows:
            QMessageBox.information(self, "Архив замеров", "Выберите один или несколько замеров.")
            return
        names = "\n".join(f"№ {row['id']} · {row['filename']}" for row in rows[:5])
        if len(rows) > 5:
            names += f"\nЕщё {len(rows) - 5}"
        answer = QMessageBox.question(
            self,
            "Архивировать замеры?",
            f"{names}\n\nЗамеры исчезнут из рабочего списка и новых сводок. Их можно восстановить из архива.",
            defaultButton=QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            count = self.project.archive_measurements([row["id"] for row in rows])
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Архив замеров", str(exc))
            return
        self.selector.refresh()
        self.status(f"Замеров в архив отправлено: {count}", 5000)

    def open_archive(self):
        ArchiveDialog(self, self.project).exec()
        self.selector.refresh()
