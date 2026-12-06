import json
from pathlib import Path

import numpy as np

from eemlab.io.json_files import read_json, write_json
from eemlab.services.laboratory import Laboratory
from eemlab.storage.project import Project


def fit(project: Project, manifest: Path, target: Path):
    lab = Laboratory(project)
    if target.exists():
        raise FileExistsError(target)
    identifier = lab.save_calibration(target.stem, read_json(manifest))
    record = lab.calibration(identifier)
    with target.open("xb") as file:
        file.write(record["model"])
    return {**json.loads(record["diagnostics"]), "calibration_id": identifier}


def analyze(project: Project, model_path: Path, identifier: int, output: Path, matrix_output: Path | None = None):
    for path in (output, matrix_output):
        if path is not None and path.exists():
            raise FileExistsError(path)
    lab = Laboratory(project)
    run = lab.analyze(lab.approved_file_id(model_path), identifier)
    model, result, prediction = run.calibration, run.result, run.prediction
    write_json(output, result)
    if matrix_output is not None and prediction is not None:
        with matrix_output.open("xb") as file:
            np.savez_compressed(
                file, ex=model.ex, em=model.em, residual=prediction.residual, reconstructed=prediction.reconstructed
            )
    return result


def freeze(project: Project, model_path: Path, codes_path: Path, output: Path):
    if output.exists():
        raise FileExistsError(output)
    lab = Laboratory(project)
    identifier = lab.freeze(output.stem, lab.approved_file_id(model_path), read_json(codes_path))
    row = next(row for row in lab.blind_runs() if row["id"] == identifier)
    with output.open("xb") as file:
        file.write(row["protocol"].encode("utf-8"))
    return json.loads(row["protocol"])["predictions"]


def score(project: Project, protocol: Path, key: Path, output: Path):
    if output.exists():
        raise FileExistsError(output)
    lab = Laboratory(project)
    result = lab.score(lab.frozen_file_id(protocol), read_json(key))
    write_json(output, result)
    return result["summary"]
