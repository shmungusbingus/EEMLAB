import os
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from eemlab.chemometrics.parafac import Factors, Result
from eemlab.core.schemas import BlindKey, CalibrationManifest


@pytest.mark.parametrize("dose", [-1, float("inf"), float("nan")])
def test_blind_key_rejects_invalid_doses(dose):
    with pytest.raises(ValidationError, match="added_mg_l"):
        BlindKey.model_validate({"pairs": [{"sample": "B", "base": "A", "added_mg_l": {"X": dose}}]})


def test_manifest_requires_four_standards():
    with pytest.raises(ValidationError, match="standards"):
        CalibrationManifest.model_validate(
            {
                "blank_controls": [1, 2, 3],
                "substances": {"X": {"roi": [250, 270, 400, 420], "standards": [{"id": 4, "mg_l": 1.0}]}},
            }
        )


def test_split_requires_convergence_in_both_halves():
    factors = Factors(np.ones((4, 2)), np.eye(2), np.eye(2), 0.01, 20, True)
    assert Result(2, factors, (0.99, 0.98), True).passes_split
    assert not Result(2, factors, (0.99, 0.98), False).passes_split


def test_qt_launch_with_empty_project(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    from PySide6.QtWidgets import QApplication

    from eemlab.storage.project import Project
    from eemlab.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    project = Project(Path(tmp_path))
    try:
        window = MainWindow(project)
        assert window.intake.palette.currentText() == "Синяя"
        assert window.selector.tree.topLevelItemCount() == 0
        assert "Импортируйте CSV" in window.intake.info.text()
        window.close()
        app.processEvents()
    finally:
        project.close()
