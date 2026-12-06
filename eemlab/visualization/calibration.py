from matplotlib.figure import Figure

from eemlab.services.results import CalibrationCurve


def draw_calibration(figure: Figure, curves: dict[str, CalibrationCurve]) -> None:
    count = len(curves)
    axes = figure.subplots((count + 1) // 2, min(count, 2), squeeze=False).ravel()
    for ax, (name, curve) in zip(axes, curves.items()):
        doses = curve["mg_l"]
        ax.scatter(doses, curve["roi_signal"], label="Замеры")
        x = [0, max(doses)]
        ax.plot(x, [curve["slope"] * dose + curve["intercept"] for dose in x], label="Регрессия")
        ax.set(title=name, xlabel="Концентрация, мг/л", ylabel="Сумма сигнала ROI")
    for ax in axes[count:]:
        ax.set_visible(False)
