"""Agro action — commercialisation window alerts and conditional price-fix recommendations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from universal_gear.core.contracts import (
    Condition,
    CostOfError,
    DecisionDriver,
    DecisionObject,
    DecisionResult,
    DecisionType,
    RiskLevel,
    Scenario,
    SimulationResult,
)
from universal_gear.core.interfaces import BaseDecider
from universal_gear.core.registry import register_action
from universal_gear.plugins.agro.config import (
    HEURISTIC_WEIGHTS,
    MARGIN_ALERT_THRESHOLD_PCT,
    MIN_CHANGES,
    MOVE_HORIZON_PERIODS,
    AgroConfig,
)

EXPIRY_DAYS = 14
RISK_RANK: dict[RiskLevel, int] = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
    RiskLevel.CRITICAL: 3,
}


@register_action("agro")
class AgroActionEmitter(BaseDecider[AgroConfig]):
    """Emits commercialisation alerts based on agro scenario analysis."""

    async def decide(self, simulation: SimulationResult) -> DecisionResult:
        if any(s.probability_method == HEURISTIC_WEIGHTS for s in simulation.scenarios):
            return DecisionResult(decisions=[self._build_unmeasured_report(simulation)])

        decisions: list[DecisionObject] = []

        upside_scenarios = self._filter_upside(simulation)
        upside_probability = sum(s.probability for s in upside_scenarios)
        if round(upside_probability, 4) >= self.config.opportunity_min_probability:
            decisions.extend(
                self._build_opportunity_alert(s, simulation.baseline, upside_probability)
                for s in upside_scenarios
            )

        downside_scenarios = self._filter_downside(simulation)
        downside_probability = sum(s.probability for s in downside_scenarios)
        if round(downside_probability, 4) >= self.config.downside_min_probability:
            decisions.extend(
                self._build_risk_alert(s, simulation.baseline, downside_probability)
                for s in downside_scenarios
            )

        if not decisions:
            decisions.append(self._build_hold_recommendation(simulation))

        decisions = self._rank_decisions(decisions)
        return DecisionResult(decisions=decisions)

    def _filter_upside(self, simulation: SimulationResult) -> list[Scenario]:
        """Scenarios above the margin, acting together if their probabilities reach the minimum."""
        baseline_price = self._baseline_price(simulation.baseline)
        return [
            s
            for s in simulation.scenarios
            if (
                not self._is_baseline(s, simulation)
                and self._scenario_price(s)
                > baseline_price * (1 + MARGIN_ALERT_THRESHOLD_PCT / 100)
            )
        ]

    def _filter_downside(self, simulation: SimulationResult) -> list[Scenario]:
        """Scenarios below the margin; they act together like the upside ones."""
        baseline_price = self._baseline_price(simulation.baseline)
        return [
            s
            for s in simulation.scenarios
            if (
                not self._is_baseline(s, simulation)
                and self._scenario_price(s)
                < baseline_price * (1 - MARGIN_ALERT_THRESHOLD_PCT / 100)
            )
        ]

    def _build_opportunity_alert(
        self, scenario: Scenario, baseline: Scenario | None, move_probability: float
    ) -> DecisionObject:
        price = self._scenario_price(scenario)
        base = self._baseline_price(baseline)
        spread = (price - base) / base * 100 if base else 0.0

        return DecisionObject(
            decision_type=DecisionType.RECOMMENDATION,
            title=f"Commercialisation opportunity: {scenario.name}",
            recommendation=(
                f"Scenario projects price at {price:.2f} BRL "
                f"({spread:+.1f}% vs baseline). "
                f"Consider holding volume to forward sell or fix {self.config.commodity} "
                "at that level. "
                f"Scenario probability {scenario.probability:.0%}; "
                f"upside scenarios together {move_probability:.0%}."
            ),
            conditions=[
                Condition(
                    description=f"Spread vs baseline > {MARGIN_ALERT_THRESHOLD_PCT}%",
                    metric="spread_vs_baseline_pct",
                    operator="gt",
                    threshold=MARGIN_ALERT_THRESHOLD_PCT,
                    window=f"{EXPIRY_DAYS} days",
                ),
            ],
            drivers=self._build_drivers(scenario),
            confidence=round(min(move_probability, 1.0), 4),
            risk_level=scenario.risk_level,
            cost_of_error=CostOfError(
                false_positive=(
                    "Volume held back for a rise that does not come stays unpriced "
                    "and exposed to a fall"
                ),
                false_negative=(
                    f"Volume sold or fixed at the baseline gives up a {spread:.1f}% rise"
                ),
                estimated_magnitude=f"{abs(spread):.1f}% of contract value",
            ),
            expires_at=datetime.now(UTC) + timedelta(days=EXPIRY_DAYS),
            source_scenarios=[scenario.scenario_id],
        )

    def _build_risk_alert(
        self, scenario: Scenario, baseline: Scenario | None, move_probability: float
    ) -> DecisionObject:
        price = self._scenario_price(scenario)
        base = self._baseline_price(baseline)
        spread = (price - base) / base * 100 if base else 0.0

        return DecisionObject(
            decision_type=DecisionType.ALERT,
            title=f"Downside risk: {scenario.name}",
            recommendation=(
                f"Scenario projects price drop to {price:.2f} BRL "
                f"({spread:+.1f}% vs baseline). "
                f"Consider hedging exposure to {self.config.commodity}. "
                f"Scenario probability {scenario.probability:.0%}; "
                f"downside scenarios together {move_probability:.0%}."
            ),
            conditions=[
                Condition(
                    description=f"Price drop > {MARGIN_ALERT_THRESHOLD_PCT}%",
                    metric="spread_vs_baseline_pct",
                    operator="lt",
                    threshold=-MARGIN_ALERT_THRESHOLD_PCT,
                    window=f"{EXPIRY_DAYS} days",
                ),
            ],
            drivers=self._build_drivers(scenario),
            confidence=round(min(move_probability, 1.0), 4),
            risk_level=scenario.risk_level,
            cost_of_error=CostOfError(
                false_positive="Unnecessary hedging cost",
                false_negative=f"Unhedged loss of ~{abs(spread):.1f}%",
                estimated_magnitude=f"{abs(spread):.1f}% of exposure",
            ),
            expires_at=datetime.now(UTC) + timedelta(days=EXPIRY_DAYS),
            source_scenarios=[scenario.scenario_id],
        )

    def _build_hold_recommendation(self, simulation: SimulationResult) -> DecisionObject:
        return DecisionObject(
            decision_type=DecisionType.REPORT,
            title=f"No actionable signal for {self.config.commodity}",
            recommendation=(
                "Current scenarios do not exceed alert thresholds. "
                "Continue monitoring. No immediate action required."
            ),
            drivers=[
                DecisionDriver(
                    name="threshold_filter",
                    weight=1.0,
                    description=f"margin threshold {MARGIN_ALERT_THRESHOLD_PCT}% not breached",
                ),
            ],
            confidence=round(max(0.0, 1.0 - self._moving_probability(simulation)), 4),
            risk_level=RiskLevel.LOW,
            cost_of_error=CostOfError(
                false_positive="Report generated unnecessarily",
                false_negative="Missed subtle market signal",
            ),
            source_scenarios=[s.scenario_id for s in simulation.scenarios],
        )

    def _build_unmeasured_report(self, simulation: SimulationResult) -> DecisionObject:
        """Report issued instead of acting when scenario probabilities are heuristic grid weights.

        Its confidence is 0.5, the convention the analyzers use for a normal-range hypothesis with
        too few states to measure.
        """
        needed = MIN_CHANGES + MOVE_HORIZON_PERIODS
        return DecisionObject(
            decision_type=DecisionType.REPORT,
            title=f"Not enough history to measure {self.config.commodity} moves",
            recommendation=(
                f"The model received fewer than {needed} weekly states of price history, "
                "so scenario probabilities are heuristic grid weights instead of measured "
                "frequencies. No decision is taken on them. Collect a longer window."
            ),
            drivers=[
                DecisionDriver(
                    name="history_length",
                    weight=1.0,
                    description=f"fewer than {needed} weekly states of price history",
                ),
            ],
            confidence=0.5,
            risk_level=RiskLevel.LOW,
            cost_of_error=CostOfError(
                false_positive="Report generated unnecessarily",
                false_negative="A move goes unflagged while the history is short",
            ),
            source_scenarios=[s.scenario_id for s in simulation.scenarios],
        )

    def _rank_decisions(self, decisions: list[DecisionObject]) -> list[DecisionObject]:
        """Assign priority scores and return sorted by priority desc."""
        ranked = [d.model_copy(update={"priority": self._compute_priority(d)}) for d in decisions]
        return sorted(ranked, key=lambda d: d.priority, reverse=True)

    def _compute_priority(self, decision: DecisionObject) -> int:
        risk = RISK_RANK.get(decision.risk_level, 0)
        return int(risk * decision.confidence * 10)

    def _build_drivers(self, scenario: Scenario) -> list[DecisionDriver]:
        return [
            DecisionDriver(
                name=a.variable,
                weight=scenario.sensitivity.get(a.variable, 0.3),
                description=f"{a.variable} = {a.assumed_value}",
            )
            for a in scenario.assumptions
        ]

    def _moving_probability(self, simulation: SimulationResult) -> float:
        moving = self._filter_upside(simulation) + self._filter_downside(simulation)
        return sum(s.probability for s in moving)

    def _is_baseline(self, scenario: Scenario, simulation: SimulationResult) -> bool:
        baseline = simulation.baseline
        return baseline is not None and scenario.scenario_id == baseline.scenario_id

    def _scenario_price(self, scenario: Scenario) -> float:
        return scenario.projected_outcome.get(
            "price_brl", scenario.projected_outcome.get("price", 0.0)
        )

    def _baseline_price(self, baseline: Scenario | None) -> float:
        if baseline is None:
            return 0.0
        return self._scenario_price(baseline)
