"""Agro monitor — backtest against real prices + source drift detection."""

from __future__ import annotations

import structlog

from universal_gear.core.contracts import (
    DecisionObject,
    DecisionResult,
    FeedbackResult,
    Scorecard,
    SourceDegradation,
)
from universal_gear.core.interfaces import BaseMonitor
from universal_gear.core.registry import register_monitor
from universal_gear.plugins.agro.config import AgroConfig

logger = structlog.get_logger()


@register_monitor("agro")
class AgroMonitor(BaseMonitor[AgroConfig]):
    """Evaluates past agro decisions and checks for source drift."""

    async def evaluate(self, decision: DecisionResult) -> FeedbackResult:
        scorecards: list[Scorecard] = []
        degradations: list[SourceDegradation] = []

        degradations.extend(await self._check_source_drift())

        for dec in decision.decisions:
            scorecard = self._evaluate_decision(dec, degradations)
            scorecards.append(scorecard)

        accuracy_trend = self._compute_accuracy_trend(scorecards)

        return FeedbackResult(
            scorecards=scorecards,
            sources_updated=len(degradations),
            thresholds_adjusted=0,
            accuracy_trend=accuracy_trend,
        )

    def _compute_accuracy_trend(self, scorecards: list[Scorecard]) -> list[float]:
        """Compute per-scorecard hit rate as an accuracy trend."""
        trend: list[float] = []
        for sc in scorecards:
            preds = sc.predictions_vs_reality
            if preds:
                hit_rate = sum(1 for p in preds if p.within_confidence) / len(preds)
                trend.append(round(hit_rate, 4))
        return trend

    def _evaluate_decision(
        self, dec: DecisionObject, degradations: list[SourceDegradation]
    ) -> Scorecard:
        """No observed outcome reaches this monitor yet, so the decision stays pending.

        Comparing a decision with itself would score every decision as a hit.
        """
        return Scorecard(
            decision_id=dec.decision_id,
            predictions_vs_reality=[],
            decision_outcome="pending",
            source_degradations=degradations,
            lessons_learned=f"Evaluation for {self.config.commodity} pending actual market data.",
        )

    async def _check_source_drift(self) -> list[SourceDegradation]:
        degradations: list[SourceDegradation] = []

        try:
            from agrobr import cepea

            products = await cepea.produtos()
            if self.config.commodity not in products:
                degradations.append(
                    SourceDegradation(
                        source_id=f"cepea-{self.config.commodity}",
                        previous_reliability=1.0,
                        current_reliability=0.0,
                        reason=(
                            f"Commodity '{self.config.commodity}' no longer "
                            f"available in CEPEA product list"
                        ),
                    )
                )
        except ImportError:
            logger.debug("agrobr.not_installed", action="skip_drift_check")
        except Exception as exc:
            logger.warning("drift_check.failed", error=str(exc))
            degradations.append(
                SourceDegradation(
                    source_id="cepea",
                    previous_reliability=1.0,
                    current_reliability=0.5,
                    reason=f"Drift check failed: {exc}",
                )
            )

        return degradations
