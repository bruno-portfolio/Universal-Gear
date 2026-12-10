"""Conditional alert emitter — filters scenarios and produces structured decisions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field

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

DEFAULT_MIN_PROBABILITY = 0.3
DEFAULT_EXPIRY_DAYS = 7


class AlertConfig(BaseModel):
    """Configuration for the conditional alert emitter."""

    min_probability: float = Field(ge=0.0, le=1.0, default=DEFAULT_MIN_PROBABILITY)
    min_risk_level: RiskLevel = RiskLevel.MEDIUM
    expiry_days: int = DEFAULT_EXPIRY_DAYS
    decision_type: DecisionType = DecisionType.ALERT


RISK_RANK: dict[RiskLevel, int] = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
    RiskLevel.CRITICAL: 3,
}


@register_action("conditional_alert")
class ConditionalAlertEmitter(BaseDecider[AlertConfig]):
    """Evaluates scenarios and emits decision objects when thresholds are met."""

    async def decide(self, simulation: SimulationResult) -> DecisionResult:
        decisions: list[DecisionObject] = []
        for group in self._group_by_direction(simulation):
            if sum(s.probability for s in group) >= self.config.min_probability:
                decisions.extend(self._build_decision(s, simulation.baseline, group) for s in group)

        if not decisions:
            decisions = [self._build_no_action_decision(simulation)]

        return DecisionResult(decisions=decisions)

    def _group_by_direction(self, simulation: SimulationResult) -> list[list[Scenario]]:
        """Scenarios at or above the minimum risk, split by the direction they move the price.

        A group acts only when its probabilities add up to the minimum: many unlikely scenarios
        moving the same way can make a likely move, and one unlikely scenario cannot act alone.
        Without a baseline there is no direction, so the risky scenarios form a single group.
        """
        min_rank = RISK_RANK.get(self.config.min_risk_level, 0)
        baseline = simulation.baseline
        upside: list[Scenario] = []
        downside: list[Scenario] = []
        undirected: list[Scenario] = []
        for s in simulation.scenarios:
            if baseline is not None and s.scenario_id == baseline.scenario_id:
                continue
            if RISK_RANK.get(s.risk_level, 0) < min_rank:
                continue
            if baseline is None:
                undirected.append(s)
            elif (spread := self._spread_pct(s, baseline)) > 0:
                upside.append(s)
            elif spread < 0:
                downside.append(s)
        return [upside, downside, undirected]

    def _risky_probability(self, simulation: SimulationResult) -> float:
        return sum(s.probability for group in self._group_by_direction(simulation) for s in group)

    def _spread_pct(self, scenario: Scenario, baseline: Scenario) -> float:
        price = scenario.projected_outcome.get("price", 0.0)
        baseline_price = baseline.projected_outcome.get("price", price)
        return (price - baseline_price) / baseline_price * 100 if baseline_price else 0.0

    def _build_decision(
        self, scenario: Scenario, baseline: Scenario | None, group: list[Scenario]
    ) -> DecisionObject:
        """Decision whose confidence is the probability of a move at least this large.

        The condition is the scenario's own spread, so its confidence adds up only the scenarios
        of the group that move at least as far; ``group`` gives the probability of the move.
        """
        price = scenario.projected_outcome.get("price", 0.0)
        spread_pct = self._spread_pct(scenario, baseline) if baseline else 0.0
        move_probability = sum(s.probability for s in group)
        at_least_this_far = sum(
            s.probability
            for s in group
            if baseline is None or abs(self._spread_pct(s, baseline)) >= abs(spread_pct)
        )

        drivers = [
            DecisionDriver(
                name=a.variable,
                weight=scenario.sensitivity.get(a.variable, 0.5),
                description=f"Assumed {a.variable} = {a.assumed_value}",
            )
            for a in scenario.assumptions
        ]

        if baseline is None:
            direction = "risk"
            move = f"projects price={price:.2f}, with no baseline to measure the move against"
            missed = "a move of unknown direction"
            conditions: list[Condition] = []
        else:
            direction = "upside" if spread_pct > 0 else "downside"
            baseline_price = baseline.projected_outcome.get("price", price)
            move = (
                f"projects {direction} of {abs(spread_pct):.1f}% "
                f"vs baseline (price={price:.2f} vs {baseline_price:.2f})"
            )
            missed = f"{direction} opportunity of ~{abs(spread_pct):.1f}%"
            conditions = [
                Condition(
                    description=f"Spread vs baseline exceeds {abs(spread_pct):.1f}%",
                    metric="spread_pct",
                    operator="gt" if spread_pct > 0 else "lt",
                    threshold=round(spread_pct, 2),
                    window=f"{self.config.expiry_days} days",
                )
            ]

        return DecisionObject(
            decision_type=self.config.decision_type,
            title=f"{direction.title()} alert: {scenario.name}",
            recommendation=(
                f"Scenario '{scenario.name}' {move}. "
                f"Risk level: {scenario.risk_level.value}. "
                f"Scenario probability {scenario.probability:.0%}; "
                f"{direction} scenarios together {move_probability:.0%}."
            ),
            conditions=conditions,
            drivers=drivers,
            confidence=round(min(at_least_this_far, 1.0), 4),
            risk_level=scenario.risk_level,
            cost_of_error=CostOfError(
                false_positive=f"Unnecessary action based on {scenario.name}",
                false_negative=f"Missed {missed}",
            ),
            expires_at=datetime.now(UTC) + timedelta(days=self.config.expiry_days),
            source_scenarios=[scenario.scenario_id],
        )

    def _build_no_action_decision(self, simulation: SimulationResult) -> DecisionObject:
        return DecisionObject(
            decision_type=DecisionType.REPORT,
            title="No actionable scenarios detected",
            recommendation=(
                "All scenarios are below the configured risk/probability thresholds. "
                "No action required at this time."
            ),
            drivers=[
                DecisionDriver(
                    name="threshold_filter",
                    weight=1.0,
                    description=(
                        f"min_probability={self.config.min_probability}, "
                        f"min_risk={self.config.min_risk_level.value}"
                    ),
                )
            ],
            confidence=round(max(0.0, 1.0 - self._risky_probability(simulation)), 4),
            risk_level=RiskLevel.LOW,
            cost_of_error=CostOfError(
                false_positive="Report generated unnecessarily",
                false_negative="Missed subtle risk signal",
            ),
            source_scenarios=[s.scenario_id for s in simulation.scenarios],
        )
