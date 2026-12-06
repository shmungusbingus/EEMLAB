from collections.abc import Callable

from PySide6.QtWidgets import QMessageBox, QVBoxLayout, QWidget

from eemlab.reports import quality
from eemlab.storage.project import Project
from eemlab.ui import group_dialog
from eemlab.ui.measurement_list import MeasurementSelector
from eemlab.ui.widgets import button, menu_button, save_path
from eemlab.ui.workers import project_task


class GroupPage(QWidget):
    def __init__(self, project: Project, selector: MeasurementSelector, colors: Callable[[], str | None]) -> None:
        super().__init__()
        self.project = project
        self.selector = selector
        self.colors = colors
        layout = QVBoxLayout(self)
        button(layout, "Спектральные индексы…", self.show_indices)
        button(layout, "Предварительный PARAFAC (о.е.)…", self.show_parafac)
        button(layout, "PARAFAC нормализованных серий (R.U.)…", lambda: self.show_parafac(analysis_type="normalized"))
        menu_button(
            layout,
            "Отчёты по проекту",
            {
                "Сводка CSV…": lambda: self.export("csv"),
                "Excel…": lambda: self.export("xlsx"),
                "Отчёт PDF…": lambda: self.export("pdf"),
            },
        )
        layout.addStretch()

    def show_indices(self) -> None:
        group_dialog.show_indices(self, self.project, self.selector.selection() or self.project.records())

    def show_parafac(self, *, analysis_type: str = "exploratory") -> None:
        group_dialog.show_parafac(
            self, self.project, self.selector.selection(), self.colors(), analysis_type=analysis_type
        )

    def export(self, suffix: str) -> None:
        target = save_path(self, "Экспорт", suffix)
        if target is None:
            return
        palette = self.colors()

        def create(project: Project, progress) -> None:
            if suffix == "pdf":
                quality.export_pdf(project, target, palette=palette)
            elif suffix == "csv":
                quality.export_csv(project, target)
            else:
                quality.export_excel(project, target)

        try:
            project_task(self, "Экспорт", self.project.path, create)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Экспорт", str(error))
