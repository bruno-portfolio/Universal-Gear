"""Finance monitor -- evaluates past decisions against actual exchange rate movements."""

from __future__ import annotations

import httpx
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
from universal_gear.plugins.finance.config import FinanceConfig

logger = structlog.get_logger()


@register_monitor("finance")
class FinanceMonitor(BaseMonitor[FinanceConfig]):
    """Evaluates past finance decisions and checks for BCB source drift."""

    async def evaluate(self, decision: DecisionResult) -> FeedbackResult:
        scorecards: list[Scorecard] = []
        degradations: list[SourceDegradation] = []

        if not self.config.sample:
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
            lessons_learned="Finance evaluation pending actual BCB data.",
        )

    async def _check_source_drift(self) -> list[SourceDegradation]:
        """Probe BCB API health to detect source degradation."""
        degradations: list[SourceDegradation] = []

        # Probe the PTAX endpoint with a minimal request
        probe_url = (
            "https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata"
            "/CotacaoDolarPeriodo(dataInicial=@di,dataFinalCotacao=@df)"
        )
        params = {
            "@di": "'01-01-2026'",
            "@df": "'01-02-2026'",
            "$format": "json",
            "$top": "1",
        }

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(probe_url, params=params)
                if not resp.is_success:
                    degradations.append(
                        SourceDegradation(
                            source_id="bcb-ptax",
                            previous_reliability=1.0,
                            current_reliability=0.5,
                            reason=(f"BCB PTAX returned HTTP {resp.status_code}"),
                        )
                    )
        except Exception as exc:
            logger.warning("drift_check.failed", error=str(exc))
            degradations.append(
                SourceDegradation(
                    source_id="bcb-ptax",
                    previous_reliability=1.0,
                    current_reliability=0.3,
                    reason=f"BCB PTAX drift check failed: {exc}",
                )
            )

        return degradations
