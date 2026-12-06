from typing import Annotated

import numpy as np
from pydantic import BaseModel, Field, FiniteFloat, PositiveInt, RootModel, model_validator

from eemlab.core.identifiers import name_key

PositiveDose = Annotated[float, Field(gt=0, allow_inf_nan=False)]
AddedDose = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class StandardInput(BaseModel):
    id: PositiveInt
    mg_l: PositiveDose


class SubstanceInput(BaseModel):
    roi: tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat]
    standards: Annotated[list[StandardInput], Field(min_length=4)]


class AxisGrid(BaseModel):
    start: FiniteFloat
    stop: FiniteFloat
    step: FiniteFloat

    @model_validator(mode="after")
    def check_grid(self):
        if not (0 < self.start < self.stop and 0 < self.step <= self.stop - self.start):
            raise ValueError("Для сетки нужны положительные начало, конец и шаг")
        count = (self.stop - self.start) / self.step
        if not 1 <= count <= 2000:
            raise ValueError("Допустимо до 2001 точки на ось")
        return self


class GridInput(BaseModel):
    ex: AxisGrid
    em: AxisGrid

    def axes(self):
        return tuple(
            axis.start + axis.step * np.arange(int(np.floor((axis.stop - axis.start) / axis.step + 1e-9)) + 1)
            for axis in (self.ex, self.em)
        )

    @model_validator(mode="after")
    def check_extent(self):
        ex, em = self.axes()
        if ex[0] < 230 or ex.size * em.size > 250_000:
            raise ValueError("Для сетки нужны Ex от 230 нм и не более 250 000 точек суммарно")
        return self


class ProcessingSettings(BaseModel):
    grid: GridInput | None = None
    smoothing_radius: Annotated[int, Field(ge=0, le=5)] = 0


class CalibrationManifest(BaseModel):
    blank_controls: Annotated[list[PositiveInt], Field(min_length=3)]
    substances: Annotated[dict[str, SubstanceInput], Field(min_length=1)]
    grid: GridInput | None = None

    @model_validator(mode="after")
    def check_names(self):
        names = {name_key(name) for name in self.substances}
        if "" in names or len(names) != len(self.substances):
            raise ValueError("Названия веществ должны быть непустыми и различаться")
        return self


class CodedMeasurements(RootModel[dict[str, PositiveInt]]):
    root: Annotated[dict[str, PositiveInt], Field(min_length=1)]


class BlindPair(BaseModel):
    sample: str
    base: str
    added_mg_l: dict[str, AddedDose]


class BlindKey(BaseModel):
    pairs: Annotated[list[BlindPair], Field(min_length=1)]
