from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
from pathlib import Path
from sqlite3 import Row
from typing import BinaryIO, Callable

import numpy as np

from eemlab.core.models import EEM, RawEEM
from eemlab.io.cary import parse_bytes, read_absorbance


def write_once(path: Path, writer: Callable[[BinaryIO], object]) -> None:
    if path.exists():
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temp = Path(temporary.name)
    try:
        with temp.open("wb") as handle:
            writer(handle)
            handle.flush()
            os.fsync(handle.fileno())

        try:
            os.link(temp, path)
        except FileExistsError:
            pass
    finally:
        temp.unlink(missing_ok=True)


class MatrixStore:
    def __init__(self, path: Path) -> None:
        self.raw_dir = path / "raw"
        self.matrix_dir = path / "matrices"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.matrix_dir.mkdir(parents=True, exist_ok=True)

    def archive_absorbance(self, path: Path | None) -> str | None:
        if path is None:
            return None
        axis, absorption = read_absorbance(path)
        buffer = io.BytesIO()
        np.savez(buffer, wavelength=axis, absorbance=absorption)
        payload = buffer.getvalue()
        digest = hashlib.sha256(payload).hexdigest()
        write_once(self.raw_dir / (digest + ".npz"), lambda handle: handle.write(payload))
        return digest

    def load_raw(self, row: Row) -> RawEEM:
        path = self.raw_dir / (row["digest"] + ".csv")
        return parse_bytes(path.read_bytes(), row["filename"])

    def load_processed(self, row: Row) -> EEM:
        info = json.loads(row["processing"])
        metadata = json.loads(row["metadata"])
        with np.load(self.matrix_dir / info["matrix"], allow_pickle=False) as data:
            masked = data["M_masked"] if "M_masked" in data else data["values"]
            return EEM(
                data["ex"],
                data["em"],
                masked,
                data["valid"],
                info["unit"],
                info["raman_area"],
                tuple(info["messages"]),
                tuple(metadata["mode"]),
                info.get("settings", {}).get("smoothing_radius", 0),
                data["M_vis"] if "M_vis" in data else None,
            )

    def absorbance(self, digest: str | None):
        if digest is None:
            return None
        with np.load(self.raw_dir / (digest + ".npz"), allow_pickle=False) as data:
            return data["wavelength"], data["absorbance"]

    def archive_csv(self, digest: str, payload: bytes) -> None:
        write_once(self.raw_dir / (digest + ".csv"), lambda handle: handle.write(payload))

    def archive_matrix(self, filename: str, matrix: EEM) -> None:
        write_once(
            self.matrix_dir / filename,
            lambda handle: np.savez_compressed(
                handle,
                ex=matrix.ex,
                em=matrix.em,
                M_masked=matrix.values,
                valid=matrix.valid,
                M_vis=matrix.display_filled(),
            ),
        )
