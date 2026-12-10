"""Scorecard formatter -- aggregated metrics from feedback scorecards."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from universal_gear.core.contracts import FeedbackResult, Scorecard

PERFECT_HIT_RATE = 1.0


def hit_rate(scorecard: Scorecard) -> float:
    """Fraction of predictions that came out as projected (``within_confidence``)."""
    preds = scorecard.predictions_vs_reality
    if not preds:
        return 0.0
    return sum(1 for p in preds if p.within_confidence) / len(preds)


def mean_absolute_error(scorecard: Scorecard) -> float:
    """Mean absolute error percentage across predictions."""
    preds = scorecard.predictions_vs_reality
    if not preds:
        return 0.0
    return sum(abs(p.error_pct) for p in preds) / len(preds)


def bias(scorecard: Scorecard) -> float:
    """Mean signed error -- positive means over-prediction."""
    preds = scorecard.predictions_vs_reality
    if not preds:
        return 0.0
    return sum(p.error_pct for p in preds) / len(preds)


def summary(feedback: FeedbackResult) -> dict[str, float]:
    """Aggregate metrics across the scorecards that compared predictions with reality.

    Pending scorecards (no observed outcome yet) are counted in ``pending`` and left out of the
    rates; with nothing evaluated the rates are 0.0 and ``evaluated`` is 0.
    """
    evaluated = [s for s in feedback.scorecards if s.predictions_vs_reality]
    pending = len(feedback.scorecards) - len(evaluated)
    if not evaluated:
        return {"hit_rate": 0.0, "mae": 0.0, "bias": 0.0, "evaluated": 0, "pending": pending}

    n = len(evaluated)
    return {
        "hit_rate": sum(hit_rate(s) for s in evaluated) / n,
        "mae": sum(mean_absolute_error(s) for s in evaluated) / n,
        "bias": sum(bias(s) for s in evaluated) / n,
        "evaluated": n,
        "pending": pending,
    }
