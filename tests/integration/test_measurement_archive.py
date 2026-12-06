import os
import sqlite3
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from eemlab.reports.quality import export_csv
from eemlab.storage.project import Project, Sample
from tests.fixtures.scans import scan


def test_archive_keeps_exact_payload_and_can_be_restored(tmp_path):
    project = Project(tmp_path / "project")
    try:
        path = scan(tmp_path / "scan.csv")
        identifier = project.import_csv(path)
        row = project.get(identifier)
        original = project.load_processed(row)
        assert project.archive_measurements([identifier, identifier]) == 1
        assert project.archive_measurements([identifier]) == 0
        assert project.records() == []
        assert [archived["id"] for archived in project.records(archived=True)] == [identifier]
        assert project.load_raw(project.get(identifier)).filename == path.name
        np.testing.assert_array_equal(project.load_processed(project.get(identifier)).values, original.values)
        with pytest.raises(ValueError, match="в архиве"):
            project.get(identifier, active_only=True)
        with pytest.raises(ValueError, match="уже в архиве"):
            project.import_csv(path)
        with pytest.raises(ValueError, match="в архиве"):
            project.update_measurement(identifier, Sample(notes="Новая запись"))
        report = tmp_path / "qc.csv"
        export_csv(project, report)
        assert "scan.csv" not in report.read_text(encoding="utf-8-sig")
        backup = tmp_path / "backup.zip"
        project.backup(backup)
        with zipfile.ZipFile(backup) as archive:
            archive.extractall(tmp_path / "restored")
        restored = Project(tmp_path / "restored")
        try:
            assert restored.records() == []
            assert restored.get(identifier)["archived_at"]
            assert restored.restore_measurements([identifier]) == 1
            assert restored.restore_measurements([identifier]) == 0
            assert restored.get(identifier, active_only=True)["id"] == identifier
            assert restored.import_csv(path) == identifier
            assert (restored.raw_dir / f"{row['digest']}.csv").read_bytes() == path.read_bytes()
        finally:
            restored.close()
    finally:
        project.close()


def test_blank_archive_and_restore_are_atomic_for_a_batch(tmp_path):
    project = Project(tmp_path / "project")
    try:
        blank = project.import_csv(scan(tmp_path / "blank.csv"), Sample(session="Day", role="BLANK"))
        water = project.import_csv(scan(tmp_path / "water.csv", 1), Sample(session="Day"), blank_id=blank)
        other = project.import_csv(scan(tmp_path / "other.csv", 2))
        with pytest.raises(ValueError, match="используется как бланк"):
            project.archive_measurements([blank, other])
        assert len(project.records()) == 3
        assert project.archive_measurements([blank, water]) == 2
        with pytest.raises(ValueError, match="Сначала восстановите бланк"):
            project.restore_measurements([water])
        with pytest.raises(ValueError, match="в архиве"):
            project.import_csv(scan(tmp_path / "late.csv", 3), Sample(session="Day"), blank_id=blank)
        assert project.restore_measurements([water, blank]) == 2
        assert len(project.records()) == 3
    finally:
        project.close()


@pytest.mark.parametrize("version", [0, 1, 2])
def test_existing_schema_migrates_with_all_measurements_active(tmp_path, version):
    with sqlite3.connect(tmp_path / "project.sqlite3") as db:
        fixtures = Path(__file__).resolve().parents[1] / "fixtures"
        db.executescript((fixtures / f"legacy_v{version}.sql").read_text(encoding="utf-8"))
        db.execute("""INSERT INTO measurements
            (id, digest, filename, role, dilution, repeat_number, metadata, qc, processing)
            VALUES (10, 'digest', 'before.csv', 'EXTERNAL_WATER', 1, 1, '{}', '{}', '{}')""")
    project = Project(tmp_path)
    try:
        assert project.db.execute("PRAGMA user_version").fetchone()[0] == 4
        assert len(project.records()) == 1
        assert project.get(10)["archived_at"] is None
        assert project.records(archived=True) == []
    finally:
        project.close()


def test_desktop_archive_cancel_confirm_and_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    from PySide6.QtWidgets import QApplication, QMessageBox

    from eemlab.ui.main_window import MainWindow
    from eemlab.ui.measurement_dialogs import ArchiveDialog

    app = QApplication.instance() or QApplication([])
    project = Project(tmp_path / "project")
    try:
        identifier = project.import_csv(scan(Path(tmp_path) / "scan.csv"))
        window = MainWindow(project)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            window.intake.archive_selected()
        assert window.selector.tree.topLevelItemCount() == 1
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            window.intake.archive_selected()
        assert window.selector.tree.topLevelItemCount() == 0
        dialog = ArchiveDialog(window, project)
        assert dialog.tree.topLevelItemCount() == 1
        assert not dialog.restore_button.isEnabled()
        dialog.tree.topLevelItem(0).setSelected(True)
        assert dialog.restore_button.isEnabled()
        dialog.restore_button.click()
        assert dialog.tree.topLevelItemCount() == 0
        dialog.accept()
        window.selector.refresh()
        assert window.selector.tree.topLevelItemCount() == 1
        assert project.get(identifier)["archived_at"] is None
        window.close()
        app.processEvents()
    finally:
        project.close()


def test_desktop_filters_filenames_and_preserves_sorting(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from eemlab.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    project = Project(tmp_path / "project")
    try:
        project.import_csv(scan(tmp_path / "БАЙКАЛ-10.csv"), Sample(session="Day", preparation="A", code="X10"))
        project.import_csv(scan(tmp_path / "Байкал-2.csv"), Sample(session="Day", preparation="A", code="X2"))
        project.import_csv(scan(tmp_path / "Эвиан.csv"), Sample(session="Other", preparation="B", code="X3"))
        source = scan(tmp_path / "Байкал-short.csv")
        lines = source.read_text(encoding="utf-8").splitlines()
        source.write_text("\n".join(lines[:105] + lines[454:]) + "\n", encoding="utf-8")
        project.import_csv(source, Sample(session="Day", preparation="A", code="X4"))

        window = MainWindow(project)

        def shown():
            return [
                window.selector.tree.topLevelItem(index).filename
                for index in range(window.selector.tree.topLevelItemCount())
                if not window.selector.tree.topLevelItem(index).isHidden()
            ]

        window.selector.filename_search.setText("байкал")
        assert shown()[:2] == ["Байкал-2.csv", "БАЙКАЛ-10.csv"]
        assert "Показано 3 из 4" == window.selector.list_count.text()
        window.selector.tree.sortByColumn(0, Qt.SortOrder.DescendingOrder)
        assert [name for name in shown() if "short" not in name] == ["БАЙКАЛ-10.csv", "Байкал-2.csv"]
        window.selector.series_filter.setCurrentIndex(window.selector.series_filter.findData("Other"))
        assert shown() == []
        assert not window.selector.selection()
        window.selector.series_filter.setCurrentIndex(window.selector.series_filter.findData("Day"))
        window.selector.qc_filter.setCurrentText("REJECT")
        assert shown() == ["Байкал-short.csv"]
        window.selector.sample_search.setText("x4")
        assert shown() == ["Байкал-short.csv"]
        window.selector.sample_search.setText("unknown")
        assert "не найдены" in window.intake.info.text()
        window.selector.reset_filters()
        assert len(shown()) == 4
        window.selector.refresh()
        assert window.selector.tree.header().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        window.close()
        app.processEvents()
    finally:
        project.close()


def test_desktop_import_summary_counts_old_new_and_bad_csv(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    from PySide6.QtWidgets import QApplication, QMessageBox

    from eemlab.ui.main_window import MainWindow
    from eemlab.ui.measurement_dialogs import ImportDialog

    app = QApplication.instance() or QApplication([])
    project = Project(tmp_path / "project")
    try:
        old = scan(tmp_path / "old.csv")
        project.import_csv(old)
        new = scan(tmp_path / "new.csv", 1)
        short = scan(tmp_path / "truncated.csv", 2)
        lines = short.read_text(encoding="utf-8").splitlines()
        short.write_text("\n".join(lines[:105] + lines[454:]) + "\n", encoding="utf-8")
        broken = tmp_path / "broken.csv"
        broken.write_text("invalid", encoding="utf-8")
        window = MainWindow(project)

        def accept_import(dialog):
            dialog.accept()
            return dialog.result()

        with patch.object(ImportDialog, "exec", accept_import), patch.object(QMessageBox, "exec"):
            window.intake.import_files([old, new, broken, short])
        assert len(project.records()) == 3
        assert window.statusBar().currentMessage() == (
            "Импорт · Добавлено: 2 · Уже было: 1 · Не импортировано: 1 · Из добавленных QC REJECT: 1"
        )
        window.close()
        app.processEvents()
    finally:
        project.close()
