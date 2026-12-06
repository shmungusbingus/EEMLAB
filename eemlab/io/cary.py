from __future__ import annotations

import csv
import re
from pathlib import Path

import numpy as np

from eemlab.core.models import Instrument, RawEEM

FOOTER_FIELDS = {
    "Ex. Slit (nm)": "ex_slit",
    "Em. Slit (nm)": "em_slit",
    "PMT voltage (V)": "pmt",
    "Excitation filter": "ex_filter",
    "Emission filter": "em_filter",
    "Corrected spectra": "corrected",
    "Start (nm)": "em_start",
    "Stop (nm)": "em_stop",
    "Collection Time": "instrument_time",
    "Ex.  Stop (nm)": "ex_stop",
    "Ex.  Start (nm)": "ex_start",
}


def _decode(data: bytes) -> tuple[str, str]:
    for encoding in ("utf-8-sig", "cp1251", "latin1"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise ValueError("Не удалось прочитать кодировку")


def _footer(lines: list[str]) -> Instrument:
    fields = {}
    numeric = {"ex_slit", "em_slit", "em_start", "em_stop", "ex_start", "ex_stop"}
    for label, key in FOOTER_FIELDS.items():
        pattern = r"^\s*" + r"\s+".join(map(re.escape, label.split())) + r"[\s,:]+(.+)$"
        for line in lines:
            match = re.match(pattern, line, re.IGNORECASE)
            if match:
                value = match[1].strip().strip('"')
                if key in numeric:
                    try:
                        value = float(value)
                    except ValueError:
                        break
                    if not np.isfinite(value) or value <= 0:
                        break
                fields[key] = value
                break
    return Instrument(**fields)


def parse_bytes(data: bytes, filename: str) -> RawEEM:
    text, encoding = _decode(data)
    lines = text.splitlines()
    for header, line in enumerate(lines[:5]):
        ex = [float(item) for item in re.findall(r"_EX_(\d+(?:\.\d+)?)", line, re.I)]
        if ex:
            break
    else:
        raise ValueError("В первых пяти строках нет заголовка длин волн Ex")
    n = len(ex)
    rows = []
    warnings = []
    cursor = header + 2
    width = None
    for cursor, line in enumerate(lines[header + 2 :], start=header + 2):
        fields = next(csv.reader([line]))
        while fields and not fields[-1].strip():
            fields.pop()
        if not fields:
            break
        try:
            values = [float(item) for item in fields]
        except ValueError:
            break
        if width is None:
            width = len(values)
            if width not in (n + 1, n * 2):
                raise ValueError(f"В таблице {width} значений для {n} длин волн Ex")
        if len(values) != width or not np.all(np.isfinite(values)):
            warnings.append(f"Строка {cursor + 1} неполная или содержит неконечные числа")
            break
        rows.append(values)
    if len(rows) < 2:
        raise ValueError("В таблице меньше двух строк измерений")
    table = np.asarray(rows)
    paired = width == n * 2 and width != n + 1
    columns = []
    for i, wavelength in enumerate(ex):
        em = table[:, i * 2 if paired else 0]
        signal = table[:, i * 2 + 1 if paired else i + 1]
        if wavelength <= 0 or np.any(em <= 0) or not np.all(np.diff(em) > 0):
            raise ValueError(f"Некорректная шкала длин волн при Ex={wavelength:g} нм")
        columns.append((em, signal))
    if len(set(ex)) < n:
        warnings.append(f"Повторяющиеся Ex: {n} столбцов, {len(set(ex))} уникальных; сигналы усредняются")
    return RawEEM(
        filename,
        encoding,
        "paired" if paired else "shared",
        np.array(ex),
        tuple(columns),
        _footer(lines[cursor:]),
        tuple(warnings),
    )


def read_eem(path: Path) -> RawEEM:
    return parse_bytes(path.read_bytes(), path.name)


def read_absorbance(path: Path) -> tuple[np.ndarray, np.ndarray]:
    text, _ = _decode(path.read_bytes())
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("Файл оптической плотности пуст")
    separator = next((char for char in (";", "\t", ",") if char in lines[0]), ",")
    rows = []
    for index, row in enumerate(csv.reader(lines, delimiter=separator), 1):
        try:
            if len(row) != 2:
                raise ValueError
            rows.append([float(cell.replace(",", ".")) for cell in row])
        except ValueError:
            if index != 1 or len(row) != 2 or not all(any(c.isalpha() for c in cell) for cell in row):
                raise ValueError(f"В строке {index} спектра поглощения нужны две величины")
    if len(rows) < 2:
        raise ValueError("В спектре поглощения меньше двух измерений")
    return tuple(np.asarray(rows, dtype=float).T)
