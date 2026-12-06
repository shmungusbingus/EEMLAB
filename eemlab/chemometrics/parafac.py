from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import linear_sum_assignment
from tensorly import cp_to_tensor
from tensorly.decomposition import non_negative_parafac

from eemlab.core.constants import ADVISORY_VERSION


@dataclass(frozen=True)
class Group:
    ids: tuple[int, ...]
    names: tuple[str, ...]
    preparations: tuple[str | None, ...]
    mode: tuple
    unit: str
    ex: np.ndarray
    em: np.ndarray
    values: np.ndarray
    mask: np.ndarray
    excluded: tuple[str, ...]
    clipped: int


@dataclass(frozen=True)
class Factors:
    weights: np.ndarray
    emission: np.ndarray
    excitation: np.ndarray
    relative_error: float
    iterations: int
    converged: bool


@dataclass(frozen=True)
class Result:
    rank: int
    factors: Factors
    split_similarity: tuple[float, ...] | None
    split_converged: bool | None = None

    @property
    def passes_split(self):
        return bool(
            self.factors.converged
            and self.split_converged
            and self.split_similarity
            and min(self.split_similarity) > 0.95
        )


def fit(values, mask, rank, *, seed=13, max_iterations=400, starts=2):
    if (
        values.ndim != 3
        or mask.shape != values.shape
        or not 1 <= rank <= min(values.shape)
        or max_iterations < 1
        or starts < 1
    ):
        raise ValueError("Неподходящий размер тензора, ранг или настройки итераций")
    if not np.isfinite(values[mask]).all() or np.any(values[mask] < 0):
        raise ValueError("Валидные точки PARAFAC должны быть конечными и неотрицательными")
    data = np.where(mask, values, 0)
    scale = float(data.max())
    if not scale:
        raise ValueError("Для PARAFAC нужен положительный сигнал")
    data /= scale
    norm = np.linalg.norm(data[mask])
    rng = np.random.default_rng(seed)
    solutions = []
    for _ in range(starts):
        model, errors = non_negative_parafac(
            data,
            rank=rank,
            mask=mask,
            init="random",
            n_iter_max=max_iterations,
            tol=1e-6,
            random_state=int(rng.integers(2**31)),
            normalize_factors=True,
            return_errors=True,
        )
        residual = data[mask] - cp_to_tensor(model)[mask]
        error = float(np.linalg.norm(residual) / norm)
        if not np.isfinite(error):
            continue
        weights, (samples, emission, excitation) = model
        samples = samples * weights * scale
        order = np.argsort(-np.linalg.norm(samples, axis=0))
        converged = len(errors) >= 2 and abs(errors[-1] - errors[-2]) < 1e-6
        solutions.append(
            Factors(samples[:, order], emission[:, order], excitation[:, order], error, len(errors), bool(converged))
        )
    if not solutions:
        raise ValueError("TensorLy не вернул конечное разложение")
    return min(solutions, key=lambda answer: answer.relative_error)


def _halves(preparations, min_groups):
    if any(not label for label in preparations):
        return None
    groups = sorted(set(preparations))
    if len(groups) < 2 * min_groups:
        return None
    order = np.random.default_rng(42).permutation(groups)
    return tuple(np.isin(preparations, order[side::2]) for side in range(2))


def _similarity(left, right):
    scores = np.minimum(left.emission.T @ right.emission, left.excitation.T @ right.excitation)
    i, j = linear_sum_assignment(-scores)
    return tuple(float(score) for score in np.clip(scores[i, j], 0, 1))


def rank_options(group):
    return range(2, min(7, len(group.ids) - 1, len(group.ex), len(group.em)) + 1)


def sweep(group, ranks=None):
    supported = rank_options(group)
    ranks = list(supported if ranks is None else dict.fromkeys(ranks))
    if not ranks or any(rank not in supported for rank in ranks):
        raise ValueError(f"Допустимые ранги для этой группы: {', '.join(map(str, supported))}")
    results = []
    for rank in ranks:
        fitted = fit(group.values, group.mask, rank)
        halves = _halves(group.preparations, max(3, rank))
        similarity = split_converged = None
        if halves is not None:
            components = [
                fit(group.values[half], group.mask[half], rank, seed=13 + side) for side, half in enumerate(halves)
            ]
            similarity = _similarity(*components)
            split_converged = all(item.converged for item in components)
        results.append(Result(rank, fitted, similarity, split_converged))
    return results


def report(group, results):
    return {
        "calculation_version": ADVISORY_VERSION,
        "analysis_type": "normalized" if group.unit == "R.U." else "exploratory",
        "interpretation": (
            "Разложение нормализованной серии. Устойчивость оценивается по Split-half."
            if group.unit == "R.U."
            else "Предварительное разложение в условных единицах."
        )
        + " Веса компонентов относительные.",
        "solver": "TensorLy non_negative_parafac",
        "instrument_mode": group.mode,
        "unit": group.unit,
        "measurement_ids": group.ids,
        "filenames": group.names,
        "ex_nm": group.ex.tolist(),
        "em_nm": group.em.tolist(),
        "excluded": group.excluded,
        "valid_points": int(group.mask.sum()),
        "masked_points": int(group.mask.size - group.mask.sum()),
        "negative_points_clipped_for_fit": group.clipped,
        "models": [
            {
                "rank": item.rank,
                "relative_error_on_observed": item.factors.relative_error,
                "iterations": item.factors.iterations,
                "converged": item.factors.converged,
                "split_half_similarity": item.split_similarity,
                "split_half_converged": item.split_converged,
                "split_half_status": (
                    "нет достаточного числа подтверждённых независимых приготовлений"
                    if item.split_similarity is None
                    else "нет сходимости полной модели или обеих половин"
                    if not (item.factors.converged and item.split_converged)
                    else "порог пройден"
                    if item.passes_split
                    else "порог не пройден"
                ),
                "relative_sample_weights": item.factors.weights.tolist(),
                "emission_profiles": item.factors.emission.tolist(),
                "excitation_profiles": item.factors.excitation.tolist(),
            }
            for item in results
        ],
    }
