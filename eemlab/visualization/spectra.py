from __future__ import annotations

from pathlib import Path

import numpy as np
from matplotlib import colormaps
from matplotlib.colors import LinearSegmentedColormap, Normalize, SymLogNorm
from matplotlib.figure import Figure

from eemlab.core.models import EEM
from eemlab.preprocessing import overlap

BLUES = colormaps["Blues"]
INTENSITY_COLORS = LinearSegmentedColormap.from_list(
    "blues_vis",
    BLUES(np.linspace(0.08, 1.0, 256)),
).with_extremes(bad="#d4d8df")


def _scale(matrices, logarithmic):
    values = np.concatenate([m.values[m.valid] for m in matrices])
    if not values.size:
        return Normalize(0, 1)
    lo, hi = min(0, float(values.min())), max(0, float(values.max()))
    if lo == hi:
        hi = lo + 1
    if logarithmic:
        peak = max(abs(lo), abs(hi))
        return SymLogNorm(linthresh=max(0.01, peak / 500), vmin=lo, vmax=hi)
    return Normalize(lo, hi)


def _colors(palette):
    return INTENSITY_COLORS if palette is None else colormaps[palette].with_extremes(bad="#d4d8df")


def _map(fig, ax, data, title, *, norm=None, logarithmic=False, filled=False, colorbar=True, palette=None):
    colors = _colors(palette)
    values = data.display_filled() if filled else data.values
    mesh = ax.pcolormesh(
        data.ex,
        data.em,
        np.ma.masked_invalid(values),
        cmap=colors,
        norm=norm if norm is not None else _scale([data], logarithmic),
        shading="nearest",
    )
    ax.set(title=title, xlabel="Возбуждение Ex, нм", ylabel="Эмиссия Em, нм")
    if colorbar:
        fig.colorbar(mesh, ax=ax, label=data.unit, pad=0.025)
    return mesh


def measurement_figure(
    raw: EEM, clean: EEM, filename: str, quality: str, *, logarithmic=False, figure=None, view="masked", palette=None
):
    fig = figure if figure is not None else Figure(figsize=(12, 7), layout="constrained")
    fig.clear()
    grid = fig.add_gridspec(2, 2, height_ratios=(3, 2))
    _map(fig, fig.add_subplot(grid[0, 0]), raw, "Исходная карта", logarithmic=logarithmic, palette=palette)
    _map(
        fig,
        fig.add_subplot(grid[0, 1]),
        clean,
        "Карта с интерполяцией для просмотра" if view == "filled" else "Карта с маской",
        logarithmic=logarithmic,
        filled=view == "filled",
        palette=palette,
    )
    ax = fig.add_subplot(grid[1, :])
    indices = np.unique(np.linspace(0, len(clean.ex) - 1, min(6, len(clean.ex))).astype(int))
    line_colors = BLUES if palette is None else colormaps[palette]
    low, high = (0.35, 0.9) if palette == "Greys" else (0.2, 0.8) if palette else (0.35, 1.0)
    for i, color in zip(indices, line_colors(np.linspace(low, high, len(indices)))):
        ax.plot(clean.em, clean.values[:, i], label=f"{clean.ex[i]:g} нм", color=color)
    ax.set(title="Срезы по измеренным Ex", xlabel="Эмиссия Em, нм", ylabel=clean.unit)
    ax.legend(ncols=3, loc="best")
    fig.suptitle(f"{filename} · {quality}", fontsize=12)
    return fig


def comparison_figure(a: EEM, b: EEM, filenames: tuple[str, str], *, logarithmic=False, figure=None, palette=None):
    if a.unit != b.unit:
        compatibility = "Разные единицы · независимые шкалы"
        shared = None
    elif a.mode != b.mode or a.mode is None or None in a.mode:
        compatibility = "Разные или неизвестные настройки прибора · независимые шкалы"
        shared = None
    else:
        try:
            aa, bb = overlap(a, b)
            if not aa.valid.any():
                raise ValueError("Нет общих валидных точек")
            a, b = aa, bb
            shared = _scale([a, b], logarithmic)
            compatibility = (
                "Общий диапазон и шкала · интенсивности без бланка ориентировочные"
                if a.unit == "о.е."
                else "Общий диапазон и шкала"
            )
        except ValueError:
            shared = None
            compatibility = "Нет совместимых измеренных точек · независимые шкалы"
    fig = figure if figure is not None else Figure(figsize=(12, 6), layout="constrained")
    fig.clear()
    axes = fig.subplots(1, 2)
    for ax, data, filename in zip(axes, (a, b), filenames):
        mesh = _map(
            fig,
            ax,
            data,
            Path(filename).stem,
            norm=shared,
            logarithmic=logarithmic,
            colorbar=shared is None,
            palette=palette,
        )
    if shared is not None:
        fig.colorbar(mesh, ax=axes, label=a.unit)
    fig.suptitle(compatibility, fontsize=11)
    return fig


def surface_figure(clean: EEM, filename: str, *, figure=None, palette=None):
    fig = figure if figure is not None else Figure(figsize=(10, 7), layout="constrained")
    fig.clear()
    ax = fig.add_subplot(projection="3d")
    ex, em = np.meshgrid(clean.ex, clean.em)
    ax.plot_surface(ex, em, clean.values, cmap=_colors(palette))
    ax.set(title=Path(filename).stem, xlabel="Ex, нм", ylabel="Em, нм", zlabel=clean.unit)
    return fig


def prediction_figure(prediction, *, figure=None, palette=None):
    from dataclasses import replace

    from matplotlib.colors import TwoSlopeNorm

    matrix = prediction.measured
    fig = figure if figure is not None else Figure(figsize=(12, 7), layout="constrained")
    fig.clear()
    grid = fig.add_gridspec(2, 3, height_ratios=(3, 2))
    simulated = replace(matrix, values=prediction.reconstructed, valid=np.isfinite(prediction.reconstructed))
    residual = replace(matrix, values=prediction.residual, valid=np.isfinite(prediction.residual))
    shared = _scale([matrix, simulated], False)
    _map(fig, fig.add_subplot(grid[0, 0]), matrix, "Измерение", norm=shared, palette=palette)
    _map(fig, fig.add_subplot(grid[0, 1]), simulated, "Восстановление NNLS", norm=shared, palette=palette)
    largest = float(np.nanmax(np.abs(residual.values))) if residual.valid.any() else 0
    norm = TwoSlopeNorm(vcenter=0, vmin=-(largest or 1), vmax=largest or 1)
    _map(fig, fig.add_subplot(grid[0, 2]), residual, "Остаток", norm=norm, palette="RdBu_r")
    ax = fig.add_subplot(grid[1, :])
    columns = np.flatnonzero(simulated.valid.any(axis=0))
    for pos in np.unique(np.linspace(0, len(columns) - 1, min(5, len(columns))).astype(int)):
        i = columns[pos]
        measured = np.where(simulated.valid[:, i], matrix.values[:, i], np.nan)
        (line,) = ax.plot(matrix.em, measured, label=f"{matrix.ex[i]:g} нм")
        ax.plot(matrix.em, simulated.values[:, i], "--", color=line.get_color())
    ax.set(title="Срезы · измерение сплошной линией, модель пунктиром", xlabel="Эмиссия Em, нм", ylabel=matrix.unit)
    if len(columns):
        ax.legend(ncols=3)
    return fig


def parafac_figure(group, result, *, figure=None, palette=None):
    from eemlab.core.models import EEM

    factors = result.factors
    fig = figure if figure is not None else Figure(layout="constrained")
    fig.clear()
    columns = min(3, result.rank)
    rows = (result.rank + columns - 1) // columns
    grid = fig.add_gridspec(rows + 1, columns, height_ratios=[2] * rows + [2])
    available = group.mask.any(axis=0)
    for idx in range(result.rank):
        spectrum = np.outer(factors.emission[:, idx], factors.excitation[:, idx])
        values = np.where(available, spectrum, np.nan)
        component = EEM(group.ex, group.em, values, available, "отн. ед.")
        _map(
            fig,
            fig.add_subplot(grid[idx // columns, idx % columns]),
            component,
            f"Компонент {idx + 1}",
            palette=palette,
        )
    ax = fig.add_subplot(grid[-1, :])
    for idx in range(result.rank):
        ax.plot(group.ids, factors.weights[:, idx], "o", label=f"{idx + 1}")
    ax.set_xticks(group.ids)
    ax.set(title="Веса компонентов по замерам", xlabel="ID замера", ylabel="Относительный вес")
    ax.legend(ncols=result.rank)
    return fig


def reference_figure(model, index, *, figure):
    from eemlab.core.models import EEM

    figure.clear()
    shape = EEM(model.ex, model.em, model.templates[..., index], model.valid, "R.U. / (мг/л)")
    _map(figure, figure.add_subplot(), shape, f"{model.names[index]} · эталонный наклон на 1 мг/л")
    return figure
