import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from eemlab.chemometrics.quantitative import Calibration, Standard, calibrate, predict
from eemlab.core.models import EEM, Instrument, RawEEM, Status
from eemlab.io.cary import parse_bytes
from eemlab.io.json_files import write_json
from eemlab.preprocessing import preprocess
from eemlab.qc import inspect
from eemlab.services.calculation import score_payload
from eemlab.storage.project import Project

FOOTER = """
Ex. Slit (nm) 10
Em. Slit (nm) 10
PMT voltage (V) Medium
Excitation filter Auto
Emission filter Auto
Corrected spectra OFF
"""
MODE = (10, 10, "medium", "auto", "auto", "off")


class InstrumentTests(unittest.TestCase):
    def test_paired_and_raw_saturation_propagation(self):
        raw = parse_bytes(
            (
                "HEADER\n,test_EX_250.00,test_EX_350.00\n,250,350\n"
                "599.5,0,600.5,1\n600.5,992,601.5,-1\n"
                "601.5,0,602.5,3\n602.5,0,603.5,4\n" + FOOTER
            ).encode(),
            "pair.csv",
        )
        self.assertEqual(raw.layout, "paired")
        self.assertEqual(raw.instrument.mode, MODE)
        self.assertEqual(inspect(raw).useful_saturated, 1)
        result = preprocess(raw)
        self.assertTrue(np.isnan(result.values[result.em == 600, 0]).all())
        self.assertTrue(np.isnan(result.values[result.em == 601, 0]).all())
        self.assertFalse(result.valid[result.em == 600, 1].any())

    def test_duplicate_ex_and_short_scan(self):
        raw = parse_bytes(
            (
                "header\n,a_EX_250.00,a_EX_250.00,a_EX_400.00\n,250,250,400\n"
                "300,2,4,0\n301,4,8,1\n302,0\nStop (nm) 800\n" + FOOTER
            ).encode(),
            "dup.csv",
        )
        self.assertEqual(raw.layout, "shared")
        self.assertEqual(raw.instrument.em_stop, 800)
        self.assertEqual(inspect(raw).status, Status.REJECT)
        self.assertEqual(len(raw.warnings), 2)
        result = preprocess(raw)
        self.assertEqual(result.values[:, 0].tolist(), [3, 6])

    def test_matched_blank_dilution_and_inner_filter(self):
        instrument = Instrument(10, 10, "Medium", "Auto", "Auto", "OFF")
        ex = np.array([250.0, 350.0, 400.0])
        em = np.arange(250.0, 701.0)
        profile = 20 * np.exp(-(((em - 403) / 8) ** 2))
        cols = tuple((em, profile if x == 350 else np.ones(em.size)) for x in ex)
        raw = RawEEM("blank.csv", "utf8", "shared", ex, cols, instrument, ())
        sample = RawEEM("sample.csv", "utf8", "shared", ex, tuple((a, y + 10) for a, y in cols), instrument, ())
        with self.assertRaisesRegex(ValueError, "подтверждённую серию"):
            preprocess(sample, blank=raw, session="a", blank_session="b")
        result = preprocess(
            sample,
            blank=raw,
            session="a",
            blank_session="a",
            dilution=2,
            absorbance=(np.array([200, 800]), np.array([0.1, 0.1])),
        )
        self.assertEqual(result.unit, "R.U.")
        self.assertAlmostEqual(result.values[em == 620, 0].item(), 20 / result.raman_area * 10**0.1)

    def test_project_preserves_and_deduplicates_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            source = path / "data.csv"
            payload = ("header\n,a_EX_250.00,a_EX_400.00\n,250,400\n300,2,0\n301,4,1\n" + FOOTER).encode()
            source.write_bytes(payload)
            alias = path / "alias.csv"
            alias.write_bytes(payload)
            project = Project(path / "project")
            try:
                first = project.import_csv(source)
                self.assertEqual(project.import_csv(source), first)
                self.assertNotEqual(project.import_csv(alias), first)
                (archived,) = project.raw_dir.glob("*.csv")
                self.assertEqual(archived.read_bytes(), payload)
                self.assertEqual(len(list(project.matrix_dir.glob("*.npz"))), 1)
            finally:
                project.close()


class ChemometricsTests(unittest.TestCase):
    def test_calibration_estimates_two_components(self):
        ex, em = np.array([250.0, 270.0, 290.0]), np.array([400.0, 410.0, 420.0, 430.0])
        background = np.ones((4, 3)) * 0.2
        a, b = np.ones((4, 3)), np.ones((4, 3))
        a[:2] *= 3
        b[2:] *= 4
        valid = np.ones((4, 3), dtype=bool)

        def matrix(values):
            return EEM(ex, em, values, valid, "R.U.", mode=MODE)

        rng = np.random.default_rng(12)
        blanks = [matrix(background + rng.normal(0, 0.002, (4, 3))) for _ in range(6)]
        series = {
            name: [Standard(dose, matrix(template * dose + background)) for dose in range(1, 5)]
            for name, template in {"A": a, "B": b}.items()
        }
        model = calibrate(series, blanks, {"A": [250, 290, 400, 410], "B": [250, 290, 420, 430]})
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "model.npz"
            model.save(out)
            model = Calibration.load(out)
            with self.assertRaises(FileExistsError):
                model.save(out)
        result = predict(model, matrix(2 * a + 3 * b + background), bootstrap=40)
        np.testing.assert_allclose(result.nnls, [2, 3], atol=0.002)
        self.assertTrue(np.isfinite(result.interval).all())
        self.assertLess(result.unexplained_fraction, 0.00001)

    def test_blind_score_counts_misses_false_positives_and_refusals(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            protocol, key, report = (base / name for name in ("protocol.json", "key.json", "report.json"))

            def measured(delta):
                return {method: {"A": {"mg_l": delta}} for method in ("roi", "nnls")}

            write_json(
                protocol,
                {
                    "substances": ["A"],
                    "lod_mg_l": {"roi": {"A": 0.2}, "nnls": {"A": 0.2}},
                    "predictions": {
                        "base": measured(0.1),
                        "miss": measured(0.15),
                        "false": measured(0.5),
                        "reject": {"refusal": "test"},
                    },
                },
            )
            write_json(
                key,
                {
                    "pairs": [
                        {"sample": name, "base": "base", "added_mg_l": {"A": dose}}
                        for name, dose in [("miss", 0.3), ("false", 0), ("reject", 0.5)]
                    ]
                },
            )
            result = score_payload(json.loads(protocol.read_text()), json.loads(key.read_text()))["summary"]
            self.assertEqual(result["roi"]["missed"], 1)
            self.assertEqual(result["roi"]["false_positives"], 1)
            self.assertEqual(result["roi"]["refusals"], 1)

    def test_blind_score_rejects_pair_from_different_bottles(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            protocol, key, report = (base / name for name in ("protocol.json", "key.json", "report.json"))
            write_json(
                protocol,
                {
                    "substances": ["A"],
                    "predictions": {
                        "B01": {"preparation": "bottle-1"},
                        "B02": {"preparation": "bottle-2"},
                    },
                },
            )
            write_json(key, {"pairs": [{"sample": "B02", "base": "B01", "added_mg_l": {"A": 1}}]})
            with self.assertRaisesRegex(ValueError, "разные коды"):
                score_payload(json.loads(protocol.read_text()), json.loads(key.read_text()))
            self.assertFalse(report.exists())


if __name__ == "__main__":
    unittest.main()
