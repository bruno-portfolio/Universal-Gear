"""Finance action -- hedge recommendations, exposure alerts, cost impact warnings."""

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
from universal_gear.plugins.finance.config import (
    EXCHANGE_ALERT_THRESHOLD_PCT,
    HEURISTIC_WEIGHTS,
    MIN_CHANGES,
    MOVE_HORIZON_PERIODS,
    FinanceConfig,
)

EXPIRY_DAYS = 14
RISK_RANK: dict[RiskLevel, int] = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
    RiskLevel.CRITICAL: 3,
}


@register_action("finance")
class FinanceActionEmitter(BaseDecider[FinanceConfig]):
    """Emits hedge recommendations, exposure alerts, and cost impact warnings."""

    async def decide(self, simulation: SimulationResult) -> DecisionResult:
        if any(s.probability_method == HEURISTIC_WEIGHTS for s in simulation.scenarios):
            return DecisionResult(decisions=[self._build_unmeasured_report(simulation)])

        decisions: list[DecisionObject] = []

        upside = self._filter_usd_strengthens(simulation)
        upside_probability = sum(s.probability for s in upside)
        if round(upside_probability, 4) >= self.config.hedge_min_probability:
            decisions.extend(
                self._build_hedge_recommendation(s, simulation.baseline, upside_probability)
                for s in upside
            )

        downside = self._filter_usd_weakens(simulation)
        downside_probability = sum(s.probability for s in downside)
        if round(downside_probability, 4) >= self.config.exposure_alert_min_probability:
            decisions.extend(
                self._build_exposure_alert(s, simulation.baseline, downside_probability)
                for s in downside
            )

        decisions.extend(self._build_cost_warnings(simulation))

        if not decisions:
            decisions.append(self._build_hold_recommendation(simulation))

        decisions = self._rank_decisions(decisions)
        return DecisionResult(decisions=decisions)

    def _filter_usd_strengthens(self, simulation: SimulationResult) -> list[Scenario]:
        """Scenarios where USD strengthens significantly vs baseline.

        They act together when their probabilities sum to the minimum; so do the other filters.
        """
        baseline_rate = self._baseline_exchange(simulation.baseline)
        return [
            s
            for s in simulation.scenarios
            if (
                not self._is_baseline(s, simulation)
                and self._scenario_exchange(s)
                > baseline_rate * (1 + EXCHANGE_ALERT_THRESHOLD_PCT / 100)
            )
        ]

    def _filter_usd_weakens(self, simulation: SimulationResult) -> list[Scenario]:
        """Scenarios where USD weakens significantly vs baseline."""
        baseline_rate = self._baseline_exchange(simulation.baseline)
        return [
            s
            for s in simulation.scenarios
            if (
                not self._is_baseline(s, simulation)
                and RISK_RANK.get(s.risk_level, 0) >= RISK_RANK[RiskLevel.MEDIUM]
                and self._scenario_exchange(s)
                < baseline_rate * (1 - EXCHANGE_ALERT_THRESHOLD_PCT / 100)
            )
        ]

    def _build_hedge_recommendation(
        self, scenario: Scenario, baseline: Scenario | None, move_probability: float
    ) -> DecisionObject:
        rate = self._scenario_exchange(scenario)
        base = self._baseline_exchange(baseline)
        spread = (rate - base) / base * 100 if base else 0.0

        return DecisionObject(
            decision_type=DecisionType.RECOMMENDATION,
            title=f"Hedge recommendation: {scenario.name}",
            recommendation=(
                f"USD/BRL projected at {rate:.4f} "
                f"({spread:+.1f}% vs baseline). "
                f"Consider FX hedging to protect BRL-denominated costs "
                f"against USD appreciation. "
                f"Scenario probability {scenario.probability:.0%}; "
                f"USD appreciation scenarios together {move_probability:.0%}."
            ),
            conditions=[
                Condition(
                    description=(f"Exchange rate deviation > {EXCHANGE_ALERT_THRESHOLD_PCT}%"),
                    metric="exchange_rate_deviation_pct",
                    operator="gt",
                    threshold=EXCHANGE_ALERT_THRESHOLD_PCT,
                    window=f"{EXPIRY_DAYS} days",
                ),
            ],
            drivers=self._build_drivers(scenario),
            confidence=round(min(move_probability, 1.0), 4),
            risk_level=scenario.risk_level,
            cost_of_error=CostOfError(
                false_positive=("Unnecessary hedging cost (option premium or forward spread)"),
                false_negative=(f"Unhedged FX exposure loses ~{abs(spread):.1f}%"),
                estimated_magnitude=f"{abs(spread):.1f}% of FX exposure",
            ),
            expires_at=datetime.now(UTC) + timedelta(days=EXPIRY_DAYS),
            source_scenarios=[scenario.scenario_id],
        )

    def _build_exposure_alert(
        self, scenario: Scenario, baseline: Scenario | None, move_probability: float
    ) -> DecisionObject:
        rate = self._scenario_exchange(scenario)
        base = self._baseline_exchange(baseline)
        spread = (rate - base) / base * 100 if base else 0.0

        return DecisionObject(
            decision_type=DecisionType.ALERT,
            title=f"Exposure alert: {scenario.name}",
            recommendation=(
                f"USD/BRL may drop to {rate:.4f} "
                f"({spread:+.1f}% vs baseline). "
                f"Review USD-denominated receivables and export pricing. "
                f"Scenario probability {scenario.probability:.0%}; "
                f"USD depreciation scenarios together {move_probability:.0%}."
            ),
            conditions=[
                Condition(
                    description=(f"Exchange rate drop > {EXCHANGE_ALERT_THRESHOLD_PCT}%"),
                    metric="exchange_rate_deviation_pct",
                    operator="lt",
                    threshold=-EXCHANGE_ALERT_THRESHOLD_PCT,
                    window=f"{EXPIRY_DAYS} days",
                ),
            ],
            drivers=self._build_drivers(scenario),
            confidence=round(min(move_probability, 1.0), 4),
            risk_level=scenario.risk_level,
            cost_of_error=CostOfError(
                false_positive="Premature adjustment to export pricing",
                false_negative=(f"Revenue shortfall of ~{abs(spread):.1f}% on USD flows"),
                estimated_magnitude=f"{abs(spread):.1f}% of USD receivables",
            ),
            expires_at=datetime.now(UTC) + timedelta(days=EXPIRY_DAYS),
            source_scenarios=[scenario.scenario_id],
        )

    def _build_cost_warnings(self, simulation: SimulationResult) -> list[DecisionObject]:
        """Emit cost impact warnings for high-risk scenarios.

        Scenarios that raise costs and scenarios that lower them form separate groups, each acting
        only when its probabilities sum to the minimum, with that sum as confidence.
        """
        rising: list[tuple[Scenario, float]] = []
        falling: list[tuple[Scenario, float]] = []
        for scenario in simulation.scenarios:
            if (
                self._is_baseline(scenario, simulation)
                or RISK_RANK.get(scenario.risk_level, 0) < RISK_RANK[RiskLevel.HIGH]
            ):
                continue
            impact_pct = (scenario.projected_outcome.get("cost_index", 1.0) - 1.0) * 100
            if abs(impact_pct) >= EXCHANGE_ALERT_THRESHOLD_PCT:
                (rising if impact_pct > 0 else falling).append((scenario, impact_pct))

        warnings: list[DecisionObject] = []
        for group in (rising, falling):
            move_probability = sum(s.probability for s, _ in group)
            if round(move_probability, 4) < self.config.cost_warning_min_probability:
                continue
            warnings.extend(
                self._build_cost_warning(scenario, impact_pct, move_probability)
                for scenario, impact_pct in group
            )
        return warnings

    def _build_cost_warning(
        self, scenario: Scenario, impact_pct: float, move_probability: float
    ) -> DecisionObject:
        cost_index = scenario.projected_outcome.get("cost_index", 1.0)
        return DecisionObject(
            decision_type=DecisionType.TRIGGER,
            title=f"Cost impact warning: {scenario.name}",
            recommendation=(
                f"Composite cost index at {cost_index:.4f} "
                f"({impact_pct:+.1f}% vs baseline). "
                f"Review import budgets and supplier contracts. "
                f"Scenario probability {scenario.probability:.0%}; "
                f"scenarios moving costs this way together {move_probability:.0%}."
            ),
            conditions=[
                Condition(
                    description="Cost index deviation exceeds threshold",
                    metric="cost_index_deviation_pct",
                    operator="gt" if impact_pct > 0 else "lt",
                    threshold=EXCHANGE_ALERT_THRESHOLD_PCT
                    if impact_pct > 0
                    else -EXCHANGE_ALERT_THRESHOLD_PCT,
                    window=f"{EXPIRY_DAYS} days",
                ),
            ],
            drivers=self._build_drivers(scenario),
            confidence=round(min(move_probability, 1.0), 4),
            risk_level=scenario.risk_level,
            cost_of_error=CostOfError(
                false_positive="Budget revision unnecessary",
                false_negative=(f"Budget overrun of ~{abs(impact_pct):.1f}%"),
                estimated_magnitude=(f"{abs(impact_pct):.1f}% of import costs"),
            ),
            expires_at=(datetime.now(UTC) + timedelta(days=EXPIRY_DAYS)),
            source_scenarios=[scenario.scenario_id],
        )

    def _build_hold_recommendation(self, simulation: SimulationResult) -> DecisionObject:
        return DecisionObject(
            decision_type=DecisionType.REPORT,
            title="No actionable macro signal",
            recommendation=(
                "Current macro scenarios do not exceed alert thresholds. "
                "Continue monitoring USD/BRL and SELIC. "
                "No immediate hedging or repricing action required."
            ),
            drivers=[
                DecisionDriver(
                    name="threshold_filter",
                    weight=1.0,
                    description=(
                        f"exchange threshold {EXCHANGE_ALERT_THRESHOLD_PCT}% not breached"
                    ),
                ),
            ],
            confidence=round(max(0.0, 1.0 - self._moving_probability(simulation)), 4),
            risk_level=RiskLevel.LOW,
            cost_of_error=CostOfError(
                false_positive="Report generated unnecessarily",
                false_negative="Missed subtle macro signal",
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
            title="Not enough history to measure USD/BRL moves",
            recommendation=(
                f"The model received fewer than {needed} weekly states of exchange rate history, "
                "so scenario probabilities are heuristic grid weights instead of measured "
                "frequencies. No decision is taken on them. Collect a longer window."
            ),
            drivers=[
                DecisionDriver(
                    name="history_length",
                    weight=1.0,
                    description=f"fewer than {needed} weekly states of exchange rate history",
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
        moving = self._filter_usd_strengthens(simulation) + self._filter_usd_weakens(simulation)
        return sum(s.probability for s in moving)

    def _is_baseline(self, scenario: Scenario, simulation: SimulationResult) -> bool:
        baseline = simulation.baseline
        return baseline is not None and scenario.scenario_id == baseline.scenario_id

    def _scenario_exchange(self, scenario: Scenario) -> float:
        return scenario.projected_outcome.get("exchange_rate", 0.0)

    def _baseline_exchange(self, baseline: Scenario | None) -> float:
        if baseline is None:
            return 0.0
        return self._scenario_exchange(baseline)
