from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from eemlab.storage.project import Project, Sample


@dataclass(frozen=True)
class ImportSummary:
    added: int
    existing: int
    rejected: int
    issues: list[str]


def import_paths(
    project: Project,
    progress: Callable[[int], None],
    *,
    files: list[Path],
    sample: Sample,
    blank_id: int | None,
    absorbance_path: Path | None,
) -> ImportSummary:
    added = existing = rejected = 0
    issues: list[str] = []
    for index, path in enumerate(files):
        scan = replace(sample, repeat=sample.repeat + index) if sample.code and len(files) > 1 else sample
        try:
            identifier, created = project.import_csv_with_status(
                path,
                scan,
                blank_id=blank_id,
                absorbance_path=absorbance_path,
            )
            if created:
                added += 1
                rejected += json.loads(project.get(identifier)["qc"])["status"] == "REJECT"
            else:
                existing += 1
        except (OSError, ValueError, sqlite3.Error) as error:
            issues.append(f"{path.name}: {error}")
        progress(index + 1)
    return ImportSummary(added, existing, rejected, issues)
