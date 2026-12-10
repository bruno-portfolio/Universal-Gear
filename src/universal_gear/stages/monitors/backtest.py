"""Backtest monitor — compares past decisions against the observed values of their conditions."""

from __future__ import annotations

from pydantic import BaseModel, Field

from universal_gear.core.contracts import (
    DecisionObject,
    DecisionResult,
    FeedbackResult,
    PredictionVsReality,
    Scorecard,
)
from universal_gear.core.interfaces import BaseMonitor
from universal_gear.core.registry import register_monitor

BENEFICIAL_THRESHOLD = 0.02
DETRIMENTAL_THRESHOLD = -0.02


class BacktestConfig(BaseModel):
    """Configuration for the backtest monitor.

    ``actuals`` maps a condition metric to the value observed once the decision window closed.
    """

    actuals: dict[str, float] = Field(default_factory=dict)


@register_monitor("backtest")
class BacktestMonitor(BaseMonitor[BacktestConfig]):
    """Evaluates decisions by checking their conditions against observed values.

    A condition counts as a hit when the observed value meets it. Decisions whose conditions have
    no observed value yet stay pending instead of being scored against an invented outcome.

    ``predicted`` is the condition's threshold. With ``conditional_alert`` the threshold is the
    scenario's projected spread, so the error measures the projection. With a fixed margin, as in
    the ``agro`` and ``finance`` actions, the error is the distance from the margin and the hit is
    the reliable metric.
    """

    async def evaluate(self, decision: DecisionResult) -> FeedbackResult:
        return FeedbackResult(
            scorecards=[self._evaluate_decision(dec) for dec in decision.decisions],
            sources_updated=0,
            thresholds_adjusted=0,
        )

    def _evaluate_decision(self, dec: DecisionObject) -> Scorecard:
        predictions = [
            PredictionVsReality(
                metric=condition.metric,
                predicted=round(condition.threshold, 4),
                actual=round(actual, 4),
                error_pct=round((condition.threshold - actual) / abs(condition.threshold) * 100, 2)
                if condition.threshold
                else 0.0,
                within_confidence=condition.holds(actual),
            )
            for condition in dec.conditions
            if (actual := self.config.actuals.get(condition.metric)) is not None
        ]

        if not predictions:
            return Scorecard(
                decision_id=dec.decision_id,
                predictions_vs_reality=[],
                decision_outcome="pending",
                lessons_learned="No observed value for this decision's conditions yet.",
            )

        outcome = self._assess_outcome(predictions)

        adjustments: list[str] = []
        if outcome == "detrimental":
            adjustments.append("Consider tightening risk thresholds")
            adjustments.append("Review sensitivity weights for key variables")

        return Scorecard(
            decision_id=dec.decision_id,
            predictions_vs_reality=predictions,
            decision_outcome=outcome,
            model_adjustments=adjustments,
        )

    def _assess_outcome(self, predictions: list[PredictionVsReality]) -> str:
        within_count = sum(1 for p in predictions if p.within_confidence)
        hit_rate = within_count / len(predictions)

        if hit_rate > (1 + BENEFICIAL_THRESHOLD) / 2:
            return "beneficial"
        if hit_rate < (1 + DETRIMENTAL_THRESHOLD) / 2:
            return "detrimental"
        return "neutral"
