from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

import numpy as np
from scipy.interpolate import griddata


class Status(IntEnum):
    OK = 0
    WARN = 1
    REJECT = 2


@dataclass(frozen=True)
class Instrument:
    ex_slit: float | None = None
    em_slit: float | None = None
    pmt: str | None = None
    ex_filter: str | None = None
    em_filter: str | None = None
    corrected: str | None = None
    em_start: float | None = None
    em_stop: float | None = None
    instrument_time: str | None = None
    ex_stop: float | None = None
    ex_start: float | None = None

    @property
    def mode(self) -> tuple:
        values = (self.ex_slit, self.em_slit, self.pmt, self.ex_filter, self.em_filter, self.corrected)
        return tuple(v.casefold() if isinstance(v, str) else v for v in values)

    @property
    def width(self) -> int:
        if self.ex_slit is None or self.em_slit is None:
            return 30
        return max(18, round(1.2 * (self.ex_slit + self.em_slit) / 2 + 6))

    @property
    def label(self) -> str:
        if self.ex_slit is None or self.em_slit is None:
            return "Щели неизвестны"
        return f"{self.ex_slit:g}/{self.em_slit:g} нм · PMT {self.pmt or '?'}"


@dataclass(frozen=True)
class RawEEM:
    filename: str
    encoding: str
    layout: str
    excitation: np.ndarray
    columns: tuple[tuple[np.ndarray, np.ndarray], ...]
    instrument: Instrument
    warnings: tuple[str, ...]

    @property
    def em_range(self) -> tuple[float, float]:
        return min(em[0] for em, _ in self.columns), max(em[-1] for em, _ in self.columns)


@dataclass(frozen=True)
class QC:
    status: Status
    messages: tuple[str, ...]
    useful_saturated: int
    total_saturated: int


@dataclass(frozen=True)
class EEM:
    ex: np.ndarray
    em: np.ndarray
    values: np.ndarray
    valid: np.ndarray
    unit: str
    raman_area: float | None = None
    messages: tuple[str, ...] = ()
    mode: tuple | None = None
    smoothing_radius: int = 0
    visual_values: np.ndarray | None = None

    def display_filled(self) -> np.ndarray:
        if self.visual_values is not None:
            return self.visual_values
        x, y = np.meshgrid(self.ex, self.em)
        bounds = self.valid.any(axis=0)
        if bounds.sum() < 2 or self.valid.sum() < 3 or not np.any(~self.valid):
            return np.maximum(self.values, 0)
        points = np.column_stack((x[self.valid], y[self.valid]))
        if np.linalg.matrix_rank(points - points[0]) < 2:
            return np.maximum(self.values, 0)
        filled = griddata(points, self.values[self.valid], (x, y), method="linear")
        for j in np.flatnonzero(bounds):
            first, last = np.flatnonzero(self.valid[:, j])[[0, -1]]
            filled[:first, j] = np.nan
            filled[last + 1 :, j] = np.nan
        filled[:, ~bounds] = np.nan
        return np.maximum(np.where(self.valid, self.values, filled), 0)
