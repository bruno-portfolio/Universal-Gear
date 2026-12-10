"""Distribution-free statistics shared by the analyzers."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Sequence


def conformal_p_value(history: Sequence[float], current: float) -> float:
    """Share of the values, current included, at least as far from their mean as the current one.

    Exact under exchangeability: if the current value is drawn like the history, the result is
    at most ``a`` with probability at most ``a``, whatever the distribution. It is never below
    ``1 / (len(history) + 1)``, so a short history cannot produce a confident outlier.
    """
    values = np.array([*history, current], dtype=float)
    scores = np.abs(values - values.mean())
    return float(np.mean(scores >= scores[-1]))


def monotone_run_p_value(length: int) -> float:
    """Chance that a symmetric random walk rises or falls at every step across ``length`` values."""
    return 2 * 0.5 ** (length - 1)


def walk_forward_deviations(values: Sequence[float], window: int | None = None) -> list[float]:
    """Score each value from the third on as the z-score analyzers score the latest one.

    A value's deviation is its difference from the mean of the values before it, in their sample
    std devs. With ``window``, only the ``window - 1`` values before it count, as in a rolling
    window of ``window`` values ending at it. A value whose history has no spread is skipped, as
    the analyzers skip it.
    """
    arr = np.asarray(values, dtype=float)
    deviations: list[float] = []
    for i in range(2, len(arr)):
        history = arr[max(0, i - window + 1) if window else 0 : i]
        std = float(np.std(history, ddof=1))
        if std == 0:
            continue
        deviations.append((float(arr[i]) - float(np.mean(history))) / std)
    return deviations


def walk_forward_p_value(past: Sequence[float], current: float) -> float:
    """Share of the deviations, the current one included, at least as far from 0 as the current.

    ``past`` holds the :func:`walk_forward_deviations` of the values before the current one, so
    each earlier period is scored against its own history, as the current one is. A wandering
    series often sits far from the mean of its earlier levels, so ranking its levels overstates
    how unusual the current one is; ranking deviations compares it with how far earlier periods
    strayed from their own past. With no past deviation the result is 1, and ``m`` past
    deviations keep it at or above ``1 / (m + 1)``.
    """
    return (1 + sum(abs(d) >= abs(current) for d in past)) / (1 + len(past))


def walk_forward_coverage(values: Sequence[float], k: float) -> tuple[int, int]:
    """Count the values within ``k`` sample std devs of the mean of the values before them.

    Returns:
        How many of the :func:`walk_forward_deviations` of ``values`` stayed within ``k``, and how
        many there are.
    """
    deviations = walk_forward_deviations(values)
    return sum(abs(d) <= k for d in deviations), len(deviations)


def same_phase_deviations(values: Sequence[float], cycle: int, min_cycles: int) -> list[float]:
    """Score each value as the seasonal analyzer scores the latest one, all phases pooled.

    A value's deviation is its difference from the mean of the values one, two, three... ``cycle``
    periods before it, in their sample std devs. A value with fewer than ``min_cycles`` such values,
    or whose same-phase values have no spread, is skipped, as the analyzer skips it.
    """
    arr = np.asarray(values, dtype=float)
    deviations: list[float] = []
    for i in range(cycle * min_cycles, len(arr)):
        same_phase = arr[i - cycle :: -cycle]
        std = float(np.std(same_phase, ddof=1))
        if std == 0:
            continue
        deviations.append((float(arr[i]) - float(np.mean(same_phase))) / std)
    return deviations


def centered_changes(values: Sequence[float], horizon: int) -> list[float]:
    """Relative changes over ``horizon`` periods, minus the mean of those changes.

    Centering removes the drift of the window, so the result describes how large the moves were,
    not their direction. Empty when there are no more than ``horizon`` values or one of them is not
    positive.
    """
    arr = np.asarray(values, dtype=float)
    if len(arr) <= horizon or np.any(arr <= 0):
        return []
    changes = arr[horizon:] / arr[:-horizon] - 1.0
    return [float(change) for change in changes - changes.mean()]


def move_shares(
    changes: Sequence[float], moves: Sequence[float], margin: float | None = None
) -> list[float]:
    """Share of the observed changes that each projected move stands for, in the order of ``moves``.

    Each change goes to the nearest move, and moves equally near split it equally. With a
    ``margin``, a change only goes to a move on its own side: up above ``margin``, down below
    ``-margin``, within otherwise. A change whose side has no move goes to the nearest move of all.
    Without a margin there are no sides.

    With a margin, one pseudo-observation joins the ``n`` changes, split in thirds at 0, just above
    ``margin`` and just below ``-margin`` and assigned like them, so each third lands on its side's
    move nearest to the margin (to 0 within). A finite window cannot rule a move out: a side never
    seen gets ``(1/3) / (n + 1)`` instead of 0, and a side seen ``k`` times ``(k + 1/3) / (n + 1)``.

    Raises:
        ValueError: If ``changes`` or ``moves`` is empty.
    """
    if len(changes) == 0 or len(moves) == 0:
        raise ValueError("move_shares needs at least one change and one move")
    edge = None if margin is None else margin * (1 + 1e-9)
    pseudo = [] if edge is None else [0.0, edge, -edge]
    weighted = [(float(change), 1.0) for change in changes] + [(p, 1 / 3) for p in pseudo]
    targets = np.asarray(moves, dtype=float)
    target_sides = _side(targets, margin)
    shares = np.zeros(len(targets))
    for change, weight in weighted:
        distance = np.abs(targets - change)
        same_side = target_sides == _side(np.asarray(change, dtype=float), margin)
        if same_side.any():
            distance = np.where(same_side, distance, np.inf)
        nearest = np.isclose(distance, distance.min())
        shares[nearest] += weight / nearest.sum()
    return [float(share) for share in shares / (len(changes) + len(pseudo) / 3)]


def _side(values: np.ndarray, margin: float | None) -> np.ndarray:
    if margin is None:
        return np.zeros_like(values)
    return np.where(values > margin, 1, np.where(values < -margin, -1, 0))
