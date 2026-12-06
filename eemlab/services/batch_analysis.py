from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from eemlab.services.laboratory import Laboratory
from eemlab.storage.project import Project


@dataclass(frozen=True)
class BatchResult:
    complete: int
    refused: int
    errors: list[str]


def analyze_batch(
    project: Project, progress: Callable[[int], None], *, calibration_id: int, identifiers: list[int]
) -> BatchResult:
    lab = Laboratory(project)
    complete = refused = 0
    errors: list[str] = []
    for index, identifier in enumerate(identifiers):
        try:
            run = lab.analyze(calibration_id, identifier)
        except (ValueError, OSError, KeyError, sqlite3.Error) as error:
            errors.append(f"№ {identifier} · {error}")
        else:
            if run.prediction is None:
                refused += 1
            else:
                complete += 1
        progress(index + 1)
    return BatchResult(complete, refused, errors)
