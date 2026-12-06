from threading import Event, get_ident

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget

from eemlab.ui.workers import project_task, run_task


def test_project_worker_keeps_ui_responsive_and_opens_its_own_connection(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    gui_thread = get_ident()
    tick = Event()
    QTimer.singleShot(0, tick.set)

    def read(project, progress):
        assert tick.wait(5)
        progress(1)
        return get_ident(), project.db.execute("PRAGMA user_version").fetchone()[0]

    worker_thread, schema = project_task(window, "Импорт CSV", tmp_path, read, total=1)
    assert worker_thread != gui_thread
    assert schema == 4
    app.processEvents()


def test_worker_errors_reach_qt_caller():
    app = QApplication.instance() or QApplication([])
    window = QWidget()

    def work(progress):
        raise ValueError("invalid input")

    with pytest.raises(ValueError, match="invalid input"):
        run_task(window, "Проверка", work)
    app.processEvents()
