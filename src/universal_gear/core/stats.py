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
