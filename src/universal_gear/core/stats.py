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


def walk_forward_coverage(values: Sequence[float], k: float) -> tuple[int, int]:
    """Count the values within ``k`` sample std devs of the mean of the values before them.

    Each value from the third on is scored as the z-score analyzers score the latest one, against
    all the values before it; a history without spread is skipped, as they skip it.

    Returns:
        How many scored values stayed within ``k``, and how many were scored.
    """
    arr = np.asarray(values, dtype=float)
    within = scored = 0
    for i in range(2, len(arr)):
        std = float(np.std(arr[:i], ddof=1))
        if std == 0:
            continue
        mean = float(np.mean(arr[:i]))
        scored += 1
        within += abs((float(arr[i]) - mean) / std) <= k
    return within, scored
