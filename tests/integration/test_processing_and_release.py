import json
import os
import sqlite3
import zipfile
from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from matplotlib.figure import Figure
from openpyxl import load_workbook

from eemlab.chemometrics import parafac
from eemlab.chemometrics.quantitative import Calibration, predict
from eemlab.core.constants import ADVISORY_VERSION
from eemlab.core.models import EEM
from eemlab.io.json_files import write_json
from eemlab.preprocessing import smooth_valid
from eemlab.reports import groups as group_reports
from eemlab.reports import quality
from eemlab.services import groups
from eemlab.storage.project import Project, Sample
from eemlab.visualization import spectra as plots
from tests.fixtures.scans import scan


def test_smoothing_uses_only_each_contiguous_segment():
    values = np.array([4.0, 8.0, np.nan, 100.0, 120.0])[:, None]
    matrix = EEM(np.array([300.0]), np.arange(400.0, 405.0), values, np.isfinite(values), "о.е.")
    np.testing.assert_equal(smooth_valid(matrix, 1).values[:, 0], [6.0, 6.0, np.nan, 110.0, 110.0])
    np.testing.assert_array_equal(smooth_valid(matrix, 1).valid, matrix.valid)
    assert smooth_valid(matrix, 0) is matrix


def test_project_grid_processing_snapshot_and_legacy_npz(tmp_path):
    project = Project(tmp_path / "project")
    try:
        index = project.import_csv(scan(tmp_path / "scan.csv"))
        original = project.get(index)
        old_file = project.matrix_dir / json.loads(original["processing"])["matrix"]
        first = project.load_processed(original)
        np.savez_compressed(old_file, ex=first.ex, em=first.em, values=first.values, valid=first.valid)
        assert project.load_processed(original).visual_values is None
        grid = {"ex": {"start": 230, "stop": 420, "step": 10}, "em": {"start": 249, "stop": 710, "step": 1}}
        project.save_processing_settings({"grid": grid, "smoothing_radius": 1})
        assert project.load_processed(original).smoothing_radius == 0
        project.update_measurement(index, Sample(), apply_current_processing=True)
        changed = project.get(index)
        processing = json.loads(changed["processing"])
        assert processing["settings"]["grid"] == grid
        matrix = project.load_processed(changed)
        assert matrix.smoothing_radius == 1
        assert (matrix.ex[0], matrix.ex[-1], matrix.em[0], matrix.em[-1]) == (230.0, 420.0, 249.0, 710.0)
        assert not matrix.valid[-1, :].any()
        assert np.isnan(matrix.values[~matrix.valid]).all()
        assert not np.isfinite(matrix.visual_values[-1, :]).any()
        with np.load(project.matrix_dir / processing["matrix"]) as saved:
            assert {"M_masked", "M_vis", "valid", "ex", "em"} == set(saved.files)
            np.testing.assert_array_equal(saved["M_vis"], matrix.display_filled())
        assert old_file.is_file()
    finally:
        project.close()


def test_dilution_migration_and_write_paths(tmp_path):
    folder = tmp_path / "project"
    project = Project(folder)
    sample = Sample(preparation="bottle", code="X")
    first = scan(tmp_path / "first.csv", 0)
    second = scan(tmp_path / "second.csv", 1)
    first_id = project.import_csv(first, sample)
    repeat = replace(sample, repeat=2)
    second_id = project.import_csv(second, repeat)
    bad = replace(repeat, dilution=2)
    with pytest.raises(ValueError, match="разбавление"):
        project.update_measurement(second_id, bad)
    with pytest.raises(ValueError, match="разбавление"):
        project.import_csv(scan(tmp_path / "third.csv", 2), replace(bad, repeat=3))
    project.close()
    with sqlite3.connect(folder / "project.sqlite3") as db:
        db.execute("DROP TABLE project_processing")
        db.execute("PRAGMA user_version=3")
        db.execute("UPDATE measurements SET dilution=2 WHERE id=?", (second_id,))
    project = Project(folder)
    try:
        with pytest.raises(ValueError, match="согласуйте"):
            project.assert_dilution(project.get(first_id))
        assert project.db.execute("SELECT dilution_factor FROM samples").fetchone()[0] is None
        project.update_measurement(second_id, repeat)
        project.assert_dilution(project.get(first_id))
        project.assert_dilution(project.get(second_id))
        assert project.db.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        project.close()


def _model(near_collinear=False):
    ex, em = np.arange(250.0, 310.0, 10.0), np.arange(450.0, 470.0)
    x, y = np.meshgrid(ex, em)
    shape = x.shape
    valid = np.ones(shape, bool)
    if near_collinear:
        templates = np.stack((np.ones(shape), 1.0 + 1e-6 * np.sin(y)), axis=-1)
    else:
        templates = np.stack((np.exp(-(((y - 455.0) / 2) ** 2)), np.exp(-(((y - 464.0) / 2) ** 2))), axis=-1)
    mode = (10.0, 10.0, "medium", "auto", "auto", "off")
    model = Calibration(
        ("A", "B"),
        ex,
        em,
        mode,
        valid,
        templates,
        np.stack([valid, valid]),
        np.ones(2),
        np.zeros(2),
        np.full(2, 0.02),
        np.full(2, 0.02),
        np.ones(shape),
        np.zeros(shape),
        np.ones(2),
        np.array([[1.0, 4.0]] * 2),
        (),
    )
    sample = EEM(ex, em, templates @ np.array([1.7, 2.2]), valid, "R.U.", mode=mode)
    return model, sample


def test_nnls_rejects_ill_conditioned_and_uninformative_spectra():
    model, sample = _model(near_collinear=True)
    assert np.linalg.matrix_rank(model.templates[model.valid]) == 2
    with pytest.raises(ValueError, match="обусловленность"):
        predict(model, sample)
    model, sample = _model()
    mask = sample.valid.copy()
    mask[13:16, :] = False
    assert mask.mean() > 0.8
    with pytest.raises(ValueError, match="энергии эталона"):
        predict(model, replace(sample, valid=mask))
    np.testing.assert_allclose(predict(model, sample).nnls, [1.7, 2.2], atol=1e-9)


def test_primary_pages_and_normalized_parafac_action(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QPushButton

    from eemlab.ui import group_dialog as group_ui
    from eemlab.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    project = Project(tmp_path / "project")
    view = MainWindow(project)
    try:
        assert [view.workspace.tabText(index) for index in range(view.workspace.count())] == [
            "Приёмка и QC",
            "Эталоны и калибровки",
            "Анализ и слепой тест",
            "Серии, PARAFAC и отчёты",
        ]
        types = []
        monkeypatch.setattr(group_ui, "show_parafac", lambda *args, **kwargs: types.append(kwargs["analysis_type"]))
        for button in view.workspace.widget(3).findChildren(QPushButton):
            if "PARAFAC" in button.text():
                button.click()
        assert types == ["exploratory", "normalized"]
    finally:
        view.close()
        app.processEvents()
        project.close()


def _excel_content(path):
    book = load_workbook(path, read_only=True)
    try:
        return {name: list(book[name].values) for name in book.sheetnames}
    finally:
        book.close()


def _source_path():
    value = os.environ.get("EEMLAB_REAL_DATA")
    if not value:
        pytest.skip("EEMLAB_REAL_DATA должен указывать на каталог исходных CSV Cary Eclipse")
    return Path(value)


def test_real_cary_exports_and_repeatable_reports(tmp_path):
    paths = sorted(_source_path().rglob("*.csv"))
    assert len(paths) == 26
    project = Project(tmp_path / "project")
    try:
        for path in paths:
            record_id = project.import_csv(path)
            row = project.get(record_id)
            assert (project.raw_dir / (row["digest"] + ".csv")).read_bytes() == path.read_bytes()
        rows = project.records()
        assert len({row["digest"] for row in rows}) == 25
        assert Counter(json.loads(row["qc"])["status"] for row in rows) == {"OK": 22, "WARN": 2, "REJECT": 2}
        assert {json.loads(row["metadata"])["layout"] for row in rows} == {"shared"}
        assert project.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not project.db.execute("PRAGMA foreign_key_check").fetchall()
        by_mode = {}
        for row in rows:
            mode = tuple(json.loads(row["metadata"])["mode"])
            if json.loads(row["qc"])["status"] != "REJECT" and None not in mode:
                by_mode.setdefault(mode, {})[row["digest"]] = row["id"]
        selected = tuple(list(max(by_mode.values(), key=len).values())[:5])
        with pytest.raises(ValueError, match="R.U."):
            groups.prepare(project, [project.get(i) for i in selected], analysis_type="normalized")
        archive = tmp_path / "backup.zip"
        project.backup(archive)
        _save_reports(project, selected, tmp_path / "before")
    finally:
        project.close()
    with zipfile.ZipFile(archive) as source:
        source.extractall(tmp_path / "restored")
    reopened = Project(tmp_path / "restored")
    try:
        _save_reports(reopened, selected, tmp_path / "after")
    finally:
        reopened.close()
    for before in (tmp_path / "before").iterdir():
        after = tmp_path / "after" / before.name
        if before.suffix == ".xlsx":
            assert _excel_content(before) == _excel_content(after)
        else:
            assert before.read_bytes() == after.read_bytes()


def _save_reports(project, selection, directory):
    directory.mkdir()
    rows = [project.get(identifier) for identifier in selection]
    params = group_reports.passport(project, rows)
    group = groups.prepare(project, rows, analysis_type="exploratory")
    results = parafac.sweep(group, [2])
    report = parafac.report(group, results)
    assert report["analysis_type"] == "exploratory"
    assert results[0].split_similarity is None
    write_json(directory / "parafac.json", report)
    group_reports.export_indices_csv(directory / "indices.csv", groups.index_table(project, rows))
    quality.export_csv(project, directory / "quality.csv")
    quality.export_excel(project, directory / "quality.xlsx")

    quality.export_pdf(project, directory / "quality.pdf")
    for suffix in ("xlsx", "pdf"):
        group_reports.export_indices(
            directory / f"indices.{suffix}", params, groups.index_table(project, rows), ADVISORY_VERSION
        )
        figure = plots.parafac_figure(group, results[0], figure=Figure(figsize=(11.7, 8.3), layout="constrained"))
        group_reports.export_parafac(
            directory / f"parafac.{suffix}", params, group, results, ADVISORY_VERSION, figures=(figure,)
        )
