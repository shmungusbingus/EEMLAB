from __future__ import annotations

import io
import json
import sqlite3

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from eemlab.chemometrics.quantitative import Calibration
from eemlab.services import file_exchange
from eemlab.services.laboratory import Laboratory
from eemlab.ui.journal import fill_tree, selected_id
from eemlab.ui.lab_dialogs import CalibrationDialog, _combo
from eemlab.ui.widgets import button, open_path, save_path
from eemlab.ui.workers import project_task
from eemlab.visualization import spectra as plots
from eemlab.visualization.calibration import draw_calibration


class CalibrationPage(QWidget):
    def __init__(self, lab: Laboratory) -> None:
        super().__init__()
        self.lab = lab
        layout = QVBoxLayout(self)
        button(layout, "Построить калибровку из манифеста…", self.fit_manifest)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        button(actions, "Новая калибровка…", self.new_calibration)
        button(actions, "Допустить выбранную…", self.approve)
        button(actions, "Карты эталонов и схожесть…", self.show_reference_maps)
        actions.addStretch()
        self.calibrations = QTreeWidget()
        self.calibrations.setHeaderLabels(["Название", "Создана (UTC)", "Статус"])
        self.calibrations.setColumnWidth(0, 360)
        layout.addWidget(self.calibrations, 1)
        self.details = QLabel()
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        self.figure = Figure(layout="constrained")
        self.canvas = FigureCanvasQTAgg(self.figure)
        layout.addWidget(self.canvas, 2)
        self.calibrations.itemSelectionChanged.connect(self.render_calibration)

        self.refresh()

    def refresh(self) -> None:
        fill_tree(
            self.calibrations,
            self.lab.calibrations(),
            lambda row: [
                f"{row['id']} · {row['name']}",
                row["created_at"],
                f"Допущена · {row['approved_by']}" if row["approved_at"] else "Черновик",
            ],
        )
        self.render_calibration()

    def render_calibration(self):
        self.figure.clear()
        identifier = selected_id(self.calibrations)
        if identifier is None:
            self.details.setText("Импортируйте бланки и эталоны, затем создайте калибровку.")
        else:
            row = self.lab.calibration(identifier)
            data = json.loads(row["diagnostics"])
            info = [f"Допуск: {row['approved_by']} · {row['approved_at']} UTC" if row["approved_at"] else "Черновик"]
            for i, name in enumerate(data["substances"]):
                info.append(
                    f"{name} · R² {data['roi_r2'][i]:.3f} · LOD ROI {data['roi_lod_mg_l'][i]:.4g}"
                    f" · LOD NNLS {data['nnls_lod_mg_l'][i]:.4g} мг/л"
                )
            info.extend(data["approval_issues"])
            self.details.setText("\n".join(info))
            draw_calibration(self.figure, data["curves"])
        self.canvas.draw_idle()

    def show_reference_maps(self):
        identifier = selected_id(self.calibrations)
        if identifier is None:
            return
        row = self.lab.calibration(identifier)
        model = Calibration.load(io.BytesIO(row["model"]))
        dialog = QDialog(self)
        dialog.resize(950, 690)
        dialog.setWindowTitle(f"Эталонные карты · {row['name']}")
        layout = QVBoxLayout(dialog)
        selection = _combo([(name, index) for index, name in enumerate(model.names)])
        layout.addWidget(selection)
        fig = Figure(layout="constrained")
        canvas = FigureCanvasQTAgg(fig)
        layout.addWidget(canvas, 2)
        table = QTableWidget(len(model.names), len(model.names))
        table.setHorizontalHeaderLabels(model.names)
        table.setVerticalHeaderLabels(model.names)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for i, values in enumerate(model.similarity()):
            for j, value in enumerate(values):
                table.setItem(i, j, QTableWidgetItem(f"{value:.3f}" + (" ⚠" if i != j and value > 0.90 else "")))
        layout.addWidget(table, 1)

        def render():
            plots.reference_figure(model, selection.currentData(), figure=fig)
            canvas.draw_idle()

        selection.currentIndexChanged.connect(render)
        render()
        dialog.exec()

    def new_calibration(self):
        if CalibrationDialog(self, self.lab).exec():
            self.refresh()

    def approve(self):
        identifier = selected_id(self.calibrations)
        if identifier is None:
            return
        name, ok = QInputDialog.getText(self, "Допуск калибровки", "Имя ответственного после проверки ряда:")
        if ok:
            try:
                self.lab.approve(identifier, name)
            except ValueError as exc:
                QMessageBox.warning(self, "Допуск калибровки", str(exc))
            self.refresh()

    def fit_manifest(self) -> None:
        manifest = open_path(self, "Манифест эталонов", "json")
        if manifest is None:
            return
        target = save_path(self, "Новая калибровка", "npz")
        if target is None:
            return
        try:
            result = project_task(
                self,
                "Калибровка",
                self.lab.project.path,
                lambda project, progress: file_exchange.fit(project, manifest, target),
            )
        except (ValueError, OSError, KeyError, TypeError, RuntimeError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Калибровка", str(error))
            return
        self.refresh()
        lines = [
            f"Черновик № {result['calibration_id']} добавлен в журнал.",
            "Эталоны: " + ", ".join(result["substances"]),
            *result["approval_issues"],
            str(target),
        ]
        QMessageBox.information(self, "Калибровка", "\n".join(lines))
