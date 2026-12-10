"""Finance model -- conditional scenario generation for Brazilian macro indicators."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from universal_gear.core.contracts import (
    Assumption,
    HypothesisResult,
    RiskLevel,
    Scenario,
    SimulationResult,
)
from universal_gear.core.interfaces import BaseSimulator
from universal_gear.core.registry import register_model
from universal_gear.core.stats import centered_changes, move_shares
from universal_gear.plugins.finance.config import (
    EXCHANGE_ALERT_THRESHOLD_PCT,
    HEURISTIC_WEIGHTS,
    HISTORICAL_FREQUENCY,
    MIN_CHANGES,
    MOVE_HORIZON_PERIODS,
    FinanceConfig,
)

if TYPE_CHECKING:
    from uuid import UUID

RISK_CRITICAL_PCT = 15.0
RISK_HIGH_PCT = 10.0
RISK_MEDIUM_PCT = 5.0
DEFAULT_VOLATILITY = 0.08


class FinanceModelConfig(BaseModel):
    """Configuration for finance scenario generation.

    The grid is relative to the baseline levels, the observed ones when the analyzer passes them
    and the configured ones otherwise: exchange moves in percent of the baseline rate, SELIC moves
    in percentage points of the baseline target. The exchange moves need one on each side of the
    5% alert margin plus one within it; otherwise past changes on a missing side go to the nearest
    move of another side.
    """

    model_config = ConfigDict(extra="forbid")

    exchange_moves_pct: list[float] = Field(
        default_factory=lambda: [-12.5, -7.5, 0.0, 7.5, 12.5],
    )
    selic_moves_pp: list[float] = Field(
        default_factory=lambda: [-1.0, 0.0, 1.0],
    )
    baseline_exchange: float = 5.75
    baseline_selic: float = 13.25
    volatility: float = DEFAULT_VOLATILITY


@register_model("finance")
class FinanceScenarioEngine(BaseSimulator[FinanceModelConfig]):
    """Generates macro scenarios from exchange rate x interest rate combinations."""

    def __init__(self, config: FinanceModelConfig | FinanceConfig) -> None:
        if isinstance(config, FinanceConfig):
            config = FinanceModelConfig()
        super().__init__(config)

    async def simulate(self, hypotheses: HypothesisResult) -> SimulationResult:
        self._apply_context(hypotheses.context)
        source_ids = [h.hypothesis_id for h in hypotheses.hypotheses]
        exchange_changes = self._changes(hypotheses.history, "exchange_rate")
        selic_changes = self._changes(hypotheses.history, "selic_rate")
        scenarios = self._build_scenarios(source_ids, exchange_changes, selic_changes)
        baseline = self._build_baseline(
            source_ids, exchange_changes, selic_changes, hypotheses.context
        )

        return SimulationResult(
            scenarios=[baseline, *scenarios],
            baseline=baseline,
        )

    def _apply_context(self, context: dict[str, float]) -> None:
        """Override baseline values with observed data from the analyzer."""
        updates: dict[str, float] = {}
        if "exchange_rate" in context:
            updates["baseline_exchange"] = context["exchange_rate"]
        if "selic_rate" in context:
            updates["baseline_selic"] = context["selic_rate"]
        if updates:
            self.config = self.config.model_copy(update=updates)

    def _build_scenarios(
        self, source_ids: list[UUID], exchange_changes: list[float], selic_changes: list[float]
    ) -> list[Scenario]:
        scenarios: list[Scenario] = []
        probabilities, _, probability_method = self._probabilities(exchange_changes, selic_changes)

        for (exchange, selic), probability in zip(self._grid(), probabilities, strict=True):
            label = f"USD/BRL {exchange:.2f} x SELIC {selic:.2f}%"
            cost_index = self._cost_index(exchange, selic)
            interval, interval_method = self._interval(exchange, exchange_changes)

            scenarios.append(
                Scenario(
                    name=label,
                    description=(f"USD/BRL at {exchange:.2f}, SELIC at {selic:.2f}% p.a."),
                    assumptions=[
                        Assumption(
                            variable="exchange_rate",
                            assumed_value=exchange,
                            justification="USD/BRL scenario assumption",
                        ),
                        Assumption(
                            variable="selic_rate",
                            assumed_value=selic,
                            justification="SELIC target rate assumption",
                        ),
                    ],
                    projected_outcome={
                        "exchange_rate": round(exchange, 4),
                        "selic_rate": round(selic, 2),
                        "cost_index": round(cost_index, 4),
                    },
                    confidence_interval=interval,
                    probability=probability,
                    probability_method=probability_method,
                    interval_method=interval_method,
                    risk_level=self._assess_risk(exchange),
                    sensitivity={
                        "exchange_rate": 0.6,
                        "selic_rate": 0.4,
                    },
                    source_hypotheses=source_ids,
                )
            )

        return scenarios

    def _build_baseline(
        self,
        source_ids: list[UUID],
        exchange_changes: list[float],
        selic_changes: list[float],
        context: dict[str, float],
    ) -> Scenario:
        exchange = self.config.baseline_exchange
        selic = self.config.baseline_selic
        cost_index = self._cost_index(exchange, selic)
        interval, interval_method = self._interval(exchange, exchange_changes)
        _, probability, probability_method = self._probabilities(exchange_changes, selic_changes)

        return Scenario(
            name="baseline (status quo)",
            description=(f"Baseline levels: USD/BRL {exchange:.2f}, SELIC {selic:.2f}% p.a."),
            assumptions=[
                Assumption(
                    variable="exchange_rate",
                    assumed_value=exchange,
                    justification=_baseline_source("exchange_rate" in context, "exchange rate"),
                ),
                Assumption(
                    variable="selic_rate",
                    assumed_value=selic,
                    justification=_baseline_source("selic_rate" in context, "SELIC rate"),
                ),
            ],
            projected_outcome={
                "exchange_rate": round(exchange, 4),
                "selic_rate": round(selic, 2),
                "cost_index": round(cost_index, 4),
            },
            confidence_interval=interval,
            probability=probability,
            probability_method=probability_method,
            interval_method=interval_method,
            risk_level=RiskLevel.MEDIUM,
            sensitivity={
                "exchange_rate": 0.6,
                "selic_rate": 0.4,
            },
            source_hypotheses=source_ids,
        )

    def _cost_index(self, exchange: float, selic: float) -> float:
        """Composite cost index: weighted combination of FX and rate impact."""
        base_ex = self.config.baseline_exchange
        base_selic = self.config.baseline_selic

        fx_impact = (exchange - base_ex) / base_ex if base_ex else 0.0
        rate_impact = (selic - base_selic) / base_selic if base_selic else 0.0

        return 1.0 + fx_impact * 0.6 + rate_impact * 0.4

    def _exchange_levels(self) -> list[float]:
        base = self.config.baseline_exchange
        return [base * (1 + move / 100) for move in self.config.exchange_moves_pct]

    def _selic_levels(self) -> list[float]:
        return [self.config.baseline_selic + move for move in self.config.selic_moves_pp]

    def _grid(self) -> list[tuple[float, float]]:
        return [
            (exchange, selic)
            for exchange in self._exchange_levels()
            for selic in self._selic_levels()
        ]

    def _changes(self, history: dict[str, list[float]], signal_name: str) -> list[float]:
        changes = centered_changes(history.get(signal_name, []), MOVE_HORIZON_PERIODS)
        return changes if len(changes) >= MIN_CHANGES else []

    def _probabilities(
        self, exchange_changes: list[float], selic_changes: list[float]
    ) -> tuple[list[float], float, str]:
        """Probability of each grid point in grid order, the baseline's, and the method behind them.

        With ``exchange_changes``, each past centered change of the rate goes to the exchange level
        whose move against the baseline is nearest on the same side of the alert margin, so the
        levels beyond the margin add up to the share of past changes that went that far. The SELIC
        levels split each exchange share by the frequency of the SELIC changes, without sides; with
        no SELIC changes the level nearest to the baseline takes it all, since no SELIC move was
        observed. The baseline carries the probability of the grid point nearest to it. Without
        exchange changes, the heuristic grid weights stay.
        """
        if not exchange_changes:
            total_weight = self._total_weight()
            return (
                [
                    round(self._weight(exchange, selic) / total_weight, 4)
                    for exchange, selic in self._grid()
                ],
                round(self._nearest_weight() / total_weight, 4),
                HEURISTIC_WEIGHTS,
            )
        base_exchange = self.config.baseline_exchange
        base_selic = self.config.baseline_selic
        exchange_moves = [level / base_exchange - 1 for level in self._exchange_levels()]
        selic_moves = [
            (level - base_selic) / base_selic if base_selic else 0.0
            for level in self._selic_levels()
        ]
        exchange_shares = move_shares(
            exchange_changes, exchange_moves, EXCHANGE_ALERT_THRESHOLD_PCT / 100
        )
        selic_shares = move_shares(selic_changes or [0.0], selic_moves)
        baseline_share = (
            exchange_shares[int(np.argmin(np.abs(exchange_moves)))]
            * selic_shares[int(np.argmin(np.abs(selic_moves)))]
        )
        return (
            [
                round(exchange_share * selic_share, 6)
                for exchange_share in exchange_shares
                for selic_share in selic_shares
            ],
            round(baseline_share, 6),
            HISTORICAL_FREQUENCY,
        )

    def _interval(
        self, exchange: float, exchange_changes: list[float]
    ) -> tuple[tuple[float, float], str]:
        """Range of a projected exchange rate and the method behind it.

        With ``exchange_changes``, the rate scaled by their 5% and 95% quantiles; without, a band
        of ``volatility`` around it.
        """
        if exchange_changes:
            low, high = (float(q) for q in np.quantile(exchange_changes, [0.05, 0.95]))
            return (
                (round(exchange * (1 + low), 4), round(exchange * (1 + high), 4)),
                "empirical_quantiles_centered",
            )
        vol = self.config.volatility
        return (round(exchange * (1 - vol), 4), round(exchange * (1 + vol), 4)), "fixed_volatility"

    def _total_weight(self) -> float:
        return sum(self._weight(exchange, selic) for exchange, selic in self._grid())

    def _nearest_weight(self) -> float:
        """Weight of the grid point closest to the baseline, which may lie off the grid."""
        return max(self._weight(exchange, selic) for exchange, selic in self._grid())

    def _weight(self, exchange: float, selic: float) -> float:
        """Heuristic weight that falls with the distance to the baseline levels.

        Probabilities are these weights divided by the sum over the scenario grid, so the grid
        sums to one; the baseline takes the weight of its nearest point.
        """
        ex_dist = abs(exchange - self.config.baseline_exchange)
        ex_spread = max(self._exchange_levels()) - min(self._exchange_levels())

        selic_dist = abs(selic - self.config.baseline_selic)
        selic_spread = max(self._selic_levels()) - min(self._selic_levels())

        norm_ex = ex_dist / ex_spread if ex_spread else 0.0
        norm_selic = selic_dist / selic_spread if selic_spread else 0.0

        avg = (norm_ex + norm_selic) / 2
        return max(0.05, 1.0 - avg)

    def _assess_risk(self, exchange: float) -> RiskLevel:
        """Assess risk based on deviation from baseline exchange rate."""
        baseline = self.config.baseline_exchange
        deviation_pct = abs(exchange - baseline) / baseline * 100 if baseline else 0.0
        if deviation_pct > RISK_CRITICAL_PCT:
            return RiskLevel.CRITICAL
        if deviation_pct > RISK_HIGH_PCT:
            return RiskLevel.HIGH
        if deviation_pct > RISK_MEDIUM_PCT:
            return RiskLevel.MEDIUM
        return RiskLevel.LOW


def _baseline_source(observed: bool, level: str) -> str:
    return f"Observed {level}" if observed else f"Configured {level} (not collected)"
