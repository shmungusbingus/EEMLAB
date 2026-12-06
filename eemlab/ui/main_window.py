from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from eemlab.services.laboratory import Laboratory
from eemlab.storage.project import Project
from eemlab.ui.analysis_page import AnalysisPage
from eemlab.ui.calibration_page import CalibrationPage
from eemlab.ui.catalog_dialog import CatalogDialog
from eemlab.ui.group_page import GroupPage
from eemlab.ui.intake_page import IntakePage
from eemlab.ui.measurement_list import MeasurementSelector
from eemlab.ui.widgets import button, menu_button, save_path
from eemlab.ui.workers import project_task


class MainWindow(QMainWindow):
    def __init__(self, project: Project) -> None:
        super().__init__()
        self.project = project
        self.setWindowTitle(f"EEM Lab · {project.path.name}")
        self.resize(1320, 840)
        self.setMinimumSize(900, 590)
        self.setAcceptDrops(True)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        self.selector = MeasurementSelector(project, self)
        lab = Laboratory(project)
        self.intake = IntakePage(project, self.selector, self.statusBar().showMessage)
        self.calibration = CalibrationPage(lab)
        self.analysis = AnalysisPage(lab, self.selector, lambda: self.intake.colors)
        self.groups = GroupPage(project, self.selector, lambda: self.intake.colors)
        self.intake.palette.currentIndexChanged.connect(self.analysis.render)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        menu_button(
            actions,
            "Проект",
            {
                "Открыть папку проекта…": self.open_project,
                "Создать проект…": lambda: self.open_project(create=True),
                "Резервная копия…": self.backup_project,
                "Изменить параметры замера…": self.intake.edit_measurement,
                "Архивировать выбранные…": self.intake.archive_selected,
                "Архив замеров…": self.intake.open_archive,
                "Справочники…": self.open_catalog,
                "Настройки обработки…": self.intake.configure_processing,
            },
        )
        button(actions, "CSV…", self.intake.choose_files)
        button(actions, "Папка…", self.intake.choose_folder)
        actions.addStretch()
        layout.addLayout(self.intake.controls())
        layout.addWidget(self.selector.controls)
        splitter = QSplitter()
        layout.addWidget(splitter, 1)
        splitter.addWidget(self.selector.tree)
        self.workspace = QTabWidget()
        self.workspace.addTab(self.intake, "Приёмка и QC")
        self.workspace.addTab(self.calibration, "Эталоны и калибровки")
        self.workspace.addTab(self.analysis, "Анализ и слепой тест")
        self.workspace.addTab(self.groups, "Серии, PARAFAC и отчёты")
        self.workspace.currentChanged.connect(self.refresh_tab)
        splitter.addWidget(self.workspace)
        splitter.setSizes([305, 1000])
        splitter.setStretchFactor(1, 1)
        self.selector.refresh()

    def refresh_tab(self) -> None:
        page = self.workspace.currentWidget()
        if page is self.calibration:
            self.calibration.refresh()
        elif page is self.analysis:
            self.analysis.refresh()

    def open_catalog(self) -> None:
        CatalogDialog(self, self.project).exec()
        self.selector.refresh()

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.intake.import_files([Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()])
        event.acceptProposedAction()

    def backup_project(self):
        target = save_path(self, "Резервная копия проекта", "zip")
        if target:
            try:
                project_task(
                    self, "Резервная копия", self.project.path, lambda project, progress: project.backup(target)
                )
            except (ValueError, OSError) as exc:
                QMessageBox.warning(self, "Резервная копия", str(exc))
            else:
                QMessageBox.information(self, "Резервная копия", str(target))

    def open_project(self, *, create=False):
        if create:
            chosen, _ = QFileDialog.getSaveFileName(self, "Название новой папки проекта")
        else:
            chosen = QFileDialog.getExistingDirectory(self, "Папка проекта")
        if not chosen:
            return
        path = Path(chosen).resolve()
        for window in QApplication.topLevelWidgets():
            if isinstance(window, MainWindow) and window.project.path.resolve() == path:
                window.showNormal()
                window.raise_()
                window.activateWindow()
                return
        if not create and not (path / "project.sqlite3").is_file():
            QMessageBox.warning(self, "Открыть проект", "В выбранной папке нет project.sqlite3.")
            return
        if create and path.exists() and (not path.is_dir() or any(path.iterdir())):
            QMessageBox.warning(self, "Создать проект", "Укажите новую или пустую папку.")
            return
        try:
            project = Project(path)
            window = MainWindow(project)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Проект", str(exc))
            return
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        window.destroyed.connect(lambda: project.close())

        QApplication.instance()._eem_windows[path] = window
        windows = QApplication.instance()._eem_windows
        window.destroyed.connect(lambda: windows.pop(path, None))
        window.show()


def launch(project, *, app=None):
    app = app or QApplication([])
    app._eem_windows = {}
    window = MainWindow(project)
    window.show()
    return app.exec()
