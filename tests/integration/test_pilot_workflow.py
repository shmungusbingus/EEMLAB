import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from eemlab.chemometrics import parafac
from eemlab.cli.commands import main
from eemlab.reports.laboratory import export
from eemlab.services import groups
from eemlab.services.calculation import build, evaluate
from eemlab.services.laboratory import Laboratory
from eemlab.storage.catalog import Catalog
from eemlab.storage.project import Project
from eemlab.visualization.spectra import prediction_figure


class PilotWorkflowTests(unittest.TestCase):
    def test_import_calibrate_analyze_freeze_and_score(self):
        with tempfile.TemporaryDirectory() as directory:
            self.run_pilot(Path(directory))

    def run_pilot(self, directory):
        def command(*args, expected=0):
            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(output):
                status = main(["--project", str(directory / "project"), *map(str, args)])
            self.assertEqual(status, expected, output.getvalue())
            return output.getvalue().strip()

        def save_json(name, data):
            path = directory / name
            path.write_text(json.dumps(data), encoding="utf-8")
            return path

        ex = np.arange(250, 371, 10)
        em = np.arange(250, 701)
        x, y = np.meshgrid(ex, em)
        baseline = 3 + 15 * (x == 350) * np.exp(-(((y - 403) / 8) ** 2))
        a = 34 * ((x >= 250) & (x <= 270)) * np.exp(-(((y - 620) / 8) ** 2))
        b = 28 * ((x >= 290) & (x <= 310)) * np.exp(-(((y - 480) / 8) ** 2))
        rng = np.random.default_rng(42)

        def import_scan(name, role, values, *options, stop=700):
            path = directory / f"{name}.csv"
            row_count = int(np.searchsorted(em, stop, side="right"))
            with path.open("w", encoding="utf-8") as file:
                file.write("Cary Eclipse fixture\n")
                file.write("," + ",".join(f"{name}_EX_{n}.00" for n in ex) + "\n")
                file.write("," + ",".join(map(str, ex)) + "\n")
                np.savetxt(file, np.column_stack((em, values))[:row_count], delimiter=",", fmt="%.9f")
                file.write(
                    "\nEx. Slit (nm) 10\nEm. Slit (nm) 10\nPMT voltage (V) Medium\n"
                    "Excitation filter Auto\nEmission filter Auto\nCorrected spectra OFF\n"
                    "Stop (nm) 700\n"
                )
            return int(command("import", path, "--role", role, "--session", "S1", *options))

        blank = import_scan("blank", "BLANK", baseline)
        controls = [
            import_scan(
                f"control-{i}",
                "BLANK",
                baseline + rng.normal(0, 0.03, x.shape),
                "--blank",
                blank,
                "--prep",
                f"control-prep-{i}",
            )
            for i in range(3)
        ]
        substances = {}
        for name, template, roi in [("A", a, [250, 270, 605, 635]), ("B", b, [290, 310, 465, 495])]:
            standards = [
                {
                    "id": import_scan(
                        f"{name}-{dose}",
                        "PURE_STD",
                        baseline + dose * template,
                        "--blank",
                        blank,
                        "--prep",
                        f"standard-{name}",
                    ),
                    "mg_l": dose,
                }
                for dose in (1, 2, 3, 4)
            ]
            substances[name] = {"roi": roi, "standards": standards}
        manifest = save_json("manifest.json", {"blank_controls": controls, "substances": substances})
        calibration = directory / "calibration.npz"
        result = json.loads(command("calibrate", manifest, calibration))
        self.assertEqual(result["substances"], ["A", "B"])

        codes = {}
        for name, va, vb, stop in [("base", 1, 1, 700), ("spike", 2, 3, 700), ("short", 3, 3, 450)]:
            codes[name] = import_scan(
                name,
                "BLIND_TEST",
                baseline + va * a + vb * b,
                "--blank",
                blank,
                "--prep",
                "bottle-1",
                "--code",
                name,
                *(("--base", "base") if name != "base" else ()),
                stop=stop,
            )
        prediction, maps = directory / "prediction.json", directory / "maps.npz"
        rejection = command("analyze", calibration, codes["spike"], prediction, expected=1)
        self.assertIn("допущенной калибровке", rejection)
        self.assertFalse(prediction.exists())
        self.check_external_draft(directory / "project", calibration, codes["spike"])
        codes_path = save_json("codes.json", codes)
        protocol = directory / "protocol.json"
        self.assertIn("допущенной калибровке", command("freeze", calibration, codes_path, protocol, expected=1))
        command("approve", result["calibration_id"], "--author", "CLI")
        tampered_model = directory / "tampered.npz"
        tampered_model.write_bytes(calibration.read_bytes() + b"\x00")
        self.assertIn(
            "допущенной калибровке", command("analyze", tampered_model, codes["spike"], prediction, expected=1)
        )
        command("analyze", calibration, codes["spike"], prediction, "--matrices", maps)
        with np.load(maps) as matrices:
            self.assertEqual(matrices["residual"].shape, x.shape)
            self.assertTrue(np.isfinite(matrices["residual"]).any())

        command("freeze", calibration, codes_path, protocol)
        snapshot = protocol.read_bytes()
        frozen = json.loads(snapshot)
        self.assertIn("refusal", frozen["predictions"]["short"])
        self.assertEqual(frozen["model_sha256"], hashlib.sha256(calibration.read_bytes()).hexdigest())
        command("freeze", calibration, codes_path, protocol, expected=1)
        self.assertEqual(protocol.read_bytes(), snapshot)

        key = save_json(
            "key.json",
            {
                "pairs": [
                    {"base": "base", "sample": "spike", "added_mg_l": {"A": 1, "B": 2}},
                    {"base": "base", "sample": "short", "added_mg_l": {"A": 2, "B": 2}},
                ]
            },
        )
        report = directory / "recovery.json"
        command("score", protocol, key, report)
        scored = json.loads(report.read_bytes())
        self.assertEqual(scored["protocol_sha256"], hashlib.sha256(snapshot).hexdigest())
        for method in ("roi", "nnls"):
            summary = scored["summary"][method]
            self.assertEqual(summary["detected_additions"], 2)
            self.assertEqual(summary["refusals"], 2)
            self.assertEqual(summary["false_positives"], 0)
            self.assertLess(summary["max_absolute_error_mg_l"], 0.002)

        project = Project(directory / "project")
        try:
            lab = Laboratory(project)
            definition = json.loads(manifest.read_text())
            for i, identifier in enumerate(controls):
                row = project.get(identifier)
                sample = project.sample_info(row)
                project.update_measurement(identifier, replace(sample, preparation=f"blank-prep-{i}"), blank_id=blank)
            for name, identifier in codes.items():
                row = project.get(identifier)
                sample = project.sample_info(row)
                project.update_measurement(
                    identifier,
                    replace(sample, code=name, base_code="base" if name != "base" else None),
                    blank_id=blank,
                )
            catalog = Catalog(project)
            catalog.save_session("S1", "Series", "2026-06-08", "", "", blank)
            assert catalog.sessions()[0]["blank_measurement_id"] == blank
            assert catalog.sessions()[0]["raman_area"] > 0
            assert len(catalog.sessions()[0]["instrument_mode_hash"]) == 64
            self.check_blank_defaults(project, blank)
            with self.assertRaisesRegex(ValueError, "уже есть"):
                catalog.save_session("S1", "Duplicate", None, "", "", None, create=True)
            catalog.save_preparation("bottle-1", "water", "Example", "Experiment")
            with self.assertRaisesRegex(ValueError, "уже есть"):
                catalog.save_preparation("bottle-1", "", "", "", create=True)
            first = project.get(codes["base"])
            self.assertEqual(project.sample_info(first).code, "base")
            model_id = lab.save_calibration("Рабочий ряд", definition)
            lab.approve(model_id, "Оператор")
            prediction_id, _, estimate, _ = lab.analyze(model_id, codes["spike"])
            self.assertGreater(prediction_id, 0)
            self.assertEqual(estimate["spectral_coverage"], 1)
            independent = project.get(codes["base"])
            same_preparation = replace(project.sample_info(independent), preparation="standard-A")
            project.update_measurement(independent["id"], same_preparation, blank_id=blank)
            with self.assertRaisesRegex(ValueError, "приготовление.*использовано"):
                lab.freeze("Проба из калибровочного приготовления", model_id, {"base": independent["id"]})
            project.update_measurement(independent["id"], project.sample_info(independent), blank_id=blank)
            lab_id = lab.freeze("Лабораторный опыт", model_id, codes)
            sample_id = project.get(codes["spike"])["sample_id"]
            assert all(row["blind_run_id"] != lab_id for row in catalog.composition(sample_id))
            assert (
                project.db.execute(
                    "SELECT COUNT(*) FROM sample_ground_truth WHERE blind_run_id=?", (lab_id,)
                ).fetchone()[0]
                == 0
            )
            substance_id = catalog.substances()[0]["id"]
            with self.assertRaisesRegex(ValueError, "только при сверке"):
                catalog.record_known_dose(sample_id, substance_id, 1, "мг/л")
            with self.assertRaises(ValueError):
                lab.score(lab_id, {"pairs": [{"sample": "wrong", "base": "base", "added_mg_l": {"A": 1}}]})
            with self.assertRaisesRegex(ValueError, "Ключ неполный.*short"):
                lab.score(lab_id, {"pairs": [{"sample": "spike", "base": "base", "added_mg_l": {"A": 1, "B": 2}}]})
            assert not project.db.execute("SELECT 1 FROM blind_scores WHERE blind_id=?", (lab_id,)).fetchall()
            assert (
                project.db.execute(
                    "SELECT COUNT(*) FROM predictions WHERE quantitative_run_id=?", (prediction_id,)
                ).fetchone()[0]
                == 4
            )
            assert (
                project.db.execute(
                    "SELECT COUNT(*) FROM predictions WHERE blind_run_id=? AND status='refusal'", (lab_id,)
                ).fetchone()[0]
                == 4
            )
            recovered = lab.score(lab_id, json.loads(key.read_text()))
            assert {
                row["name"]: row["added_concentration"]
                for row in catalog.composition(sample_id)
                if row["blind_run_id"] == lab_id
            } == {"A": 1, "B": 2}
            for method in ("roi", "nnls"):
                assert recovered["summary"][method]["low_range_max_absolute_error_mg_l"] < 0.002
                assert recovered["summary"][method]["mixture_max_absolute_error_mg_l"] < 0.002
            grid = {"ex": {"start": 250, "stop": 375, "step": 5}, "em": {"start": 254, "stop": 700, "step": 2}}
            refined, _ = build(project, {**definition, "grid": grid})
            assert np.array_equal(refined.ex[[0, -1]], [250, 375])
            assert not refined.valid[:, -1].any()
            evaluated, prediction = evaluate(project, refined, project.get(codes["spike"]))
            assert evaluated["spectral_coverage"] == 1
            assert evaluated["nnls"]["B"]["mg_l"] == pytest.approx(3, abs=0.002)
            fig = prediction_figure(prediction)
            assert len(fig.axes[-1].lines) == 10
            normalized = groups.prepare(
                project,
                [project.get(item["id"]) for item in substances["A"]["standards"]],
                analysis_type="normalized",
            )
            fits = parafac.sweep(normalized, [2])
            assert parafac.report(normalized, fits)["analysis_type"] == "normalized"
            assert project.db.execute("PRAGMA foreign_key_check").fetchall() == []
            self.assertEqual(recovered["summary"]["roi"]["detected_additions"], 2)
            self.check_journal_widgets(project, model_id, lab_id)
            self.assertEqual(project.archive_measurements([codes["spike"], controls[0]]), 2)
            self.assertEqual(lab.calibration(model_id)["approved_by"], "Оператор")
            self.assertEqual(lab.blind_runs()[0]["digest"], recovered["protocol_sha256"])
            self.assertEqual(lab.predictions()[0]["measurement_id"], codes["spike"])
            with self.assertRaisesRegex(ValueError, "в архиве"):
                lab.analyze(model_id, codes["spike"])
            prediction_id, _, _, _ = lab.analyze(model_id, codes["base"])
            self.assertGreater(prediction_id, 0)
            with self.assertRaisesRegex(ValueError, "Сверка уже сохранена"):
                lab.score(lab_id, json.loads(key.read_text()))
            for suffix in ("pdf", "xlsx"):
                output = directory / f"study.{suffix}"
                export(output, "blind", "Слепой опыт", recovered)
                self.assertGreater(output.stat().st_size, 1000)
                export(directory / f"estimate.{suffix}", "quantitative", "Расчёт", estimate)
            backup = directory / "project.zip"
            project.backup(backup)
            with zipfile.ZipFile(backup) as archive:
                archive.extractall(directory / "restored")
            restored = Project(directory / "restored")
            try:
                self.assertEqual(len(restored.records()), len(project.records()))
                self.assertEqual(Laboratory(restored).blind_runs()[0]["digest"], recovered["protocol_sha256"])
                self.check_report_replay(directory, restored, lab_id, codes["spike"])
                assert (
                    len([row for row in Catalog(restored).composition(sample_id) if row["blind_run_id"] == lab_id])
                    == 2
                )
                assert restored.db.execute("PRAGMA foreign_key_check").fetchall() == []
                np.testing.assert_array_equal(
                    restored.load_processed(restored.get(codes["base"])).valid, project.load_processed(first).valid
                )
            finally:
                restored.close()
        finally:
            project.close()

    def check_external_draft(self, folder, model, measurement):
        from unittest.mock import patch

        from PySide6.QtWidgets import QApplication, QMessageBox

        from eemlab.ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        project = Project(folder)
        try:
            window = MainWindow(project)
            with (
                patch("eemlab.ui.analysis_page.open_path", return_value=model),
                patch.object(window.selector, "selection", return_value=[project.get(measurement)]),
                patch.object(QMessageBox, "warning") as notice,
            ):
                window.analysis.quantitative(external=True)
            assert "допущенной калибровке" in notice.call_args.args[-1]
            assert window.analysis.analysis is None
            assert not window.analysis.lab.predictions()
            window.close()
            app.processEvents()
        finally:
            project.close()

    def check_report_replay(self, directory, project, experiment, measurement):
        from openpyxl import load_workbook

        journal = Laboratory(project)
        blind = next(row for row in journal.blind_runs() if row["id"] == experiment)
        quantitative = next(row for row in journal.predictions() if row["measurement_id"] == measurement)
        for kind, title, source, name in (
            ("blind", "Слепой опыт", blind, "study"),
            ("quantitative", "Расчёт", quantitative, "estimate"),
        ):
            pdf = directory / f"{name}-restored.pdf"
            export(pdf, kind, title, json.loads(source["result"]))
            assert pdf.read_bytes() == (directory / f"{name}.pdf").read_bytes()
            workbook_path = directory / f"{name}-restored.xlsx"
            export(workbook_path, kind, title, json.loads(source["result"]))
            original = load_workbook(directory / f"{name}.xlsx", read_only=True)
            restored = load_workbook(workbook_path, read_only=True)
            try:
                assert original.sheetnames == restored.sheetnames
                assert all(
                    list(original[sheet].values) == list(restored[sheet].values) for sheet in original.sheetnames
                )
            finally:
                original.close()
                restored.close()

    def check_blank_defaults(self, project, blank):
        from PySide6.QtWidgets import QApplication

        from eemlab.ui.measurement_dialogs import ImportDialog

        app = QApplication.instance() or QApplication([])
        form = ImportDialog(None, project, 1)
        series = form.fields["session"]
        series.setText("S1")
        series.editingFinished.emit()
        assert form.fields["real_date"].text() == "2026-06-08"
        assert form.blank.currentData() == blank
        series.setText("OTHER")
        series.editingFinished.emit()
        assert form.fields["real_date"].text() == ""
        assert form.blank.currentData() is None
        series.setText("S1")
        series.editingFinished.emit()
        form.role.setCurrentIndex(form.role.findData("BLANK"))
        assert form.blank.currentData() is None
        form.close()
        app.processEvents()

    def check_journal_widgets(self, project, model_id, lab_id):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from eemlab.ui.journal import select_id
        from eemlab.ui.lab_dialogs import CalibrationDialog, FreezeDialog
        from eemlab.ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        window = MainWindow(project)
        try:
            self.assertEqual(window.workspace.count(), 4)
            calibration_page = window.calibration
            blind = window.analysis.blind_log
            select_id(calibration_page.calibrations, model_id)
            self.assertIn("R²", calibration_page.details.text())
            self.assertEqual(len([axis for axis in calibration_page.figure.axes if axis.has_data()]), 2)
            select_id(blind.tree, lab_id)
            self.assertIn("SHA-256", blind.details.text())
            self.assertGreater(blind.summary.topLevelItemCount(), 0)
            calibration = CalibrationDialog(window, calibration_page.lab)
            freeze = FreezeDialog(window, blind.lab)
            self.assertEqual(calibration.blanks.topLevelItemCount(), 3)
            self.assertEqual(len(calibration.standards), 8)
            self.assertEqual(freeze.model.count(), 2)
            self.assertEqual(freeze.table.rowCount(), 3)
        finally:
            window.close()
            app.processEvents()
