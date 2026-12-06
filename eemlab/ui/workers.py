from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar, cast

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QVBoxLayout, QWidget

from eemlab.storage.project import Project

T = TypeVar("T")
Progress = Callable[[int], None]


class TaskSignals(QObject):
    finished = Signal(object)
    failed = Signal(object)
    progressed = Signal(int)


class Task(QRunnable):
    def __init__(self, work: Callable[[Progress], object]) -> None:
        super().__init__()
        self.work = work
        self.signals = TaskSignals()

    def run(self) -> None:
        try:
            answer = self.work(self.signals.progressed.emit)
        except Exception as error:
            self.signals.failed.emit(error)
        else:
            self.signals.finished.emit(answer)


class ProgressWindow(QDialog):
    def __init__(self, parent: QWidget, title: str, total: int) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setMinimumWidth(340)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(title))
        self.bar = QProgressBar(self)
        self.bar.setRange(0, total)
        layout.addWidget(self.bar)
        self.answer: object = None
        self.error: Exception | None = None

    def reject(self) -> None:
        return

    def complete(self, answer: object) -> None:
        self.answer = answer
        self.accept()

    def fail(self, error: Exception) -> None:
        self.error = error
        self.accept()


def run_task(parent: QWidget, title: str, work: Callable[[Progress], T], *, total: int = 0) -> T:
    dialog = ProgressWindow(parent, title, total)
    task = Task(work)
    task.signals.finished.connect(dialog.complete, Qt.ConnectionType.QueuedConnection)
    task.signals.failed.connect(dialog.fail, Qt.ConnectionType.QueuedConnection)
    task.signals.progressed.connect(dialog.bar.setValue, Qt.ConnectionType.QueuedConnection)
    QThreadPool.globalInstance().start(task)
    dialog.exec()
    if dialog.error is not None:
        raise dialog.error
    return cast(T, dialog.answer)


def project_task(
    parent: QWidget, title: str, path: Path, work: Callable[[Project, Progress], T], *, total: int = 0
) -> T:
    def execute(progress: Progress) -> T:
        project = Project(path)
        try:
            return work(project, progress)
        finally:
            project.close()

    return run_task(parent, title, execute, total=total)
