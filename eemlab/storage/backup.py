import os
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from eemlab.storage.matrix_store import MatrixStore


def backup_project(db: sqlite3.Connection, files: MatrixStore, destination: Path) -> None:
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        snapshot = Path(folder) / "project.sqlite3"
        target = sqlite3.connect(snapshot)
        try:
            db.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Не удалось проверить резервную копию базы")
        finally:
            target.close()
        archive = Path(folder) / "project.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as out:
            out.write(snapshot, "project.sqlite3")
            for directory in (files.raw_dir, files.matrix_dir):
                for path in sorted(directory.iterdir()):
                    if path.is_file() and path.suffix in {".csv", ".npz"}:
                        out.write(path, f"{directory.name}/{path.name}")
        os.link(archive, destination)
