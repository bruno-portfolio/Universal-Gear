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
