"""Unit tests for finance plugin stages: config, analyzer, model, action, monitor."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from rich.console import Console

from universal_gear.cli.panels import render_track_record
from universal_gear.core.contracts import (
    Assumption,
    CompressionResult,
    Condition,
    CostOfError,
    DecisionDriver,
    DecisionObject,
    DecisionResult,
    DecisionType,
    Granularity,
    Hypothesis,
    HypothesisResult,
    HypothesisStatus,
    MarketState,
    RiskLevel,
    Scenario,
    SignalValue,
    SimulationResult,
    SourceDegradation,
    ValidationCriterion,
)
from universal_gear.core.pipeline import Pipeline
from universal_gear.plugins.finance.action import (
    EXCHANGE_ALERT_THRESHOLD_PCT,
    FinanceActionEmitter,
)
from universal_gear.plugins.finance.analyzer import (
    MIN_STATES_FOR_ANALYSIS,
    FinanceAnalyzer,
)
from universal_gear.plugins.finance.collector import BCBCollector
from universal_gear.plugins.finance.config import (
    INDICATOR_UNITS,
    SGS_SERIES,
    FinanceConfig,
)
from universal_gear.plugins.finance.model import (
    FinanceModelConfig,
    FinanceScenarioEngine,
)
from universal_gear.plugins.finance.monitor import FinanceMonitor
from universal_gear.plugins.finance.processor import FinanceProcessor

NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


def _make_state(
    value: float,
    signal_name: str = "exchange_rate",
    week_offset: int = 0,
    unit: str = "BRL/USD",
) -> MarketState:
    """Build a MarketState with a single signal."""
    base = NOW
    return MarketState(
        domain="finance",
        period_start=base + timedelta(weeks=week_offset),
        period_end=base + timedelta(weeks=week_offset + 1),
        granularity=Granularity.WEEKLY,
        signals=[SignalValue(name=signal_name, value=value, unit=unit)],
        lineage=[uuid4()],
        source_reliability=0.95,
    )


def _make_compression(
    values: list[float],
    signal_name: str = "exchange_rate",
) -> CompressionResult:
    """Build a CompressionResult from a list of values."""
    states = [_make_state(v, signal_name=signal_name, week_offset=i) for i, v in enumerate(values)]
    return CompressionResult(
        states=states,
        records_consumed=len(values) * 7,
        records_produced=len(values),
    )


def _make_hypothesis() -> Hypothesis:
    """Build a minimal valid Hypothesis."""
    return Hypothesis(
        statement="Test hypothesis",
        rationale="For testing",
        status=HypothesisStatus.PENDING,
        confidence=0.7,
        valid_until=NOW + timedelta(days=30),
        validation_criteria=[
            ValidationCriterion(
                metric="exchange_rate_zscore",
                operator="gt",
                threshold=2.0,
                description="Exchange rate deviation persists",
            ),
        ],
        falsification_criteria=[
            ValidationCriterion(
                metric="exchange_rate_zscore",
                operator="between",
                threshold=(-1.0, 1.0),
                description="Rate returns within 1 std dev",
            ),
        ],
        source_states=[uuid4()],
    )


def _make_hypothesis_result(n: int = 1) -> HypothesisResult:
    """Build a HypothesisResult with n hypotheses."""
    return HypothesisResult(
        hypotheses=[_make_hypothesis() for _ in range(n)],
        states_analyzed=4,
    )


TEN = [0.06, 0.06, -0.06, -0.06, 0.0, 0.0, 0.02, -0.02, 0.01, -0.01]
ONE_IN_TEN = [0.06, -0.06, 0.0, 0.0, 0.0, 0.0, 0.01, -0.01, 0.02, -0.02]
BIG = [0.12, -0.12, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
QUIET = [0.02, -0.02, 0.01, -0.01, 0.0, 0.0, 0.03, -0.03, 0.01, -0.01]


def _series_from_changes(changes: list[float], start: float) -> list[float]:
    values = [start, start]
    for change in changes:
        values.append(values[-2] * (1 + change))
    return values


def _history_result(
    history: dict[str, list[float]], context: dict[str, float] | None = None
) -> HypothesisResult:
    """Build a HypothesisResult carrying observed levels and their weekly history."""
    return HypothesisResult(
        hypotheses=[_make_hypothesis()],
        states_analyzed=4,
        context=context or {},
        history=history,
    )


def _grid(result: SimulationResult) -> list[Scenario]:
    return [s for s in result.scenarios if s.scenario_id != result.baseline.scenario_id]


async def _decisions_from_changes(
    changes: list[float], config: FinanceConfig | None = None
) -> DecisionResult:
    """Run a USD/BRL series built from ``changes`` through the default model and the action."""
    rates = _series_from_changes(changes, 5.0)
    hr = _history_result({"exchange_rate": rates}, {"exchange_rate": rates[-1]})
    simulation = await FinanceScenarioEngine(FinanceModelConfig()).simulate(hr)
    return await FinanceActionEmitter(config or FinanceConfig()).decide(simulation)


def _decision_kinds(result: DecisionResult) -> Counter[tuple[DecisionType, str]]:
    return Counter((d.decision_type, d.title.split(":")[0]) for d in result.decisions)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class TestFinanceConfig:
    @pytest.mark.offline
    def test_default_indicators(self):
        cfg = FinanceConfig()
        assert cfg.indicators == ["usd_brl", "selic"]

    @pytest.mark.offline
    def test_default_currency(self):
        cfg = FinanceConfig()
        assert cfg.base_currency == "BRL"

    @pytest.mark.offline
    def test_default_granularity(self):
        cfg = FinanceConfig()
        assert cfg.granularity == "weekly"

    @pytest.mark.offline
    def test_default_window_is_26_weeks(self):
        cfg = FinanceConfig()
        window = date.fromisoformat(cfg.date_end) - date.fromisoformat(cfg.date_start)
        assert window == timedelta(weeks=26)

    @pytest.mark.offline
    def test_sgs_series_known(self):
        assert "selic" in SGS_SERIES
        assert "ipca" in SGS_SERIES

    @pytest.mark.offline
    def test_indicator_units_known(self):
        assert INDICATOR_UNITS["usd_brl"] == "BRL/USD"
        assert INDICATOR_UNITS["selic"] == "% p.a."
        assert INDICATOR_UNITS["ipca"] == "% m/m"

    @pytest.mark.offline
    def test_finance_config_min_probability_defaults(self):
        cfg = FinanceConfig()
        assert cfg.hedge_min_probability == 0.15
        assert cfg.exposure_alert_min_probability == 0.04
        assert cfg.cost_warning_min_probability == 0.03

    @pytest.mark.offline
    def test_finance_config_min_probability_out_of_range_is_rejected(self):
        with pytest.raises(ValidationError, match="hedge_min_probability"):
            FinanceConfig(hedge_min_probability=1.5)


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------


class TestFinanceAnalyzer:
    def _make_analyzer(self, **kwargs) -> FinanceAnalyzer:
        return FinanceAnalyzer(config=FinanceConfig(**kwargs))

    @pytest.mark.offline
    async def test_returns_null_hypothesis_when_insufficient_data(self):
        analyzer = self._make_analyzer()
        compression = _make_compression([5.5, 5.6])
        assert len(compression.states) < MIN_STATES_FOR_ANALYSIS

        result = await analyzer.analyze(compression)
        assert len(result.hypotheses) == 1
        assert "within normal range" in result.hypotheses[0].statement

    @pytest.mark.offline
    async def test_returns_empty_when_std_zero(self):
        analyzer = self._make_analyzer()
        compression = _make_compression([5.5, 5.5, 5.5, 5.5, 5.5])

        result = await analyzer.analyze(compression)
        anomaly = [h for h in result.hypotheses if "std dev" in h.statement.lower()]
        assert anomaly == []

    @pytest.mark.offline
    async def test_below_mean_hypothesis_is_confirmed_only_by_a_drop(self):
        analyzer = self._make_analyzer()
        result = await analyzer.analyze(_make_compression([5.50, 5.52, 5.48, 5.51, 4.0]))
        (hypothesis,) = [h for h in result.hypotheses if "below" in h.statement]

        assert hypothesis.evaluate({"exchange_rate_zscore": -2.5}) == HypothesisStatus.CONFIRMED
        assert hypothesis.evaluate({"exchange_rate_zscore": 1.2}) == HypothesisStatus.PENDING

    @pytest.mark.offline
    async def test_anomaly_confidence_counts_earlier_periods_that_strayed_as_far(self):
        analyzer = self._make_analyzer()
        rates = [5.0, 4.9, 4.0, 4.8, 4.7, 3.5]
        result = await analyzer.analyze(_make_compression(rates))

        (hypothesis,) = [h for h in result.hypotheses if "std devs" in h.statement]
        assert "3.0 std devs below" in hypothesis.statement
        assert hypothesis.confidence == pytest.approx(1 - 2 / 4)
        assert "walk-forward p-value 0.50" in hypothesis.rationale

    @pytest.mark.offline
    async def test_normal_range_hypothesis_is_rejected_by_a_drop(self):
        analyzer = self._make_analyzer()
        result = await analyzer.analyze(_make_compression([5.5, 5.6]))

        (hypothesis,) = result.hypotheses
        assert hypothesis.evaluate({"exchange_rate_zscore": -2.5}) == HypothesisStatus.REJECTED

    @pytest.mark.offline
    async def test_normal_range_confidence_is_the_walk_forward_coverage(self):
        analyzer = self._make_analyzer()
        rates = [5.00, 5.10, 5.05, 5.14, 5.50, 5.20, 5.25, 5.22]
        result = await analyzer.analyze(_make_compression(rates))

        (hypothesis,) = result.hypotheses
        assert "within normal range" in hypothesis.statement
        assert hypothesis.confidence == pytest.approx(5 / 6, abs=1e-4)
        assert "in 5 of 6 periods (83%)" in hypothesis.rationale

    @pytest.mark.offline
    async def test_normal_range_confidence_with_too_few_states_is_even(self):
        analyzer = self._make_analyzer()
        result = await analyzer.analyze(_make_compression([5.5, 5.6]))

        (hypothesis,) = result.hypotheses
        assert hypothesis.confidence == 0.5
        assert "Too few states to measure" in hypothesis.rationale

    @pytest.mark.offline
    async def test_normal_range_rationale_counts_weeks_not_states(self):
        analyzer = self._make_analyzer()
        rates = [5.50, 5.52, 5.48, 5.51, 5.49]
        states = [
            _make_state(value, signal_name=name, week_offset=week)
            for week, rate in enumerate(rates)
            for name, value in (("exchange_rate", rate), ("selic_rate", 13.75))
        ]
        compression = CompressionResult(
            states=states, records_consumed=len(states), records_produced=len(states)
        )

        result = await analyzer.analyze(compression)

        (hypothesis,) = result.hypotheses
        assert len(compression.states) == 10
        assert "detected across 5 weeks." in hypothesis.rationale

    @pytest.mark.offline
    async def test_detects_exchange_anomaly_above(self):
        analyzer = self._make_analyzer()
        # Small variance in history, then a big spike
        values = [5.50, 5.52, 5.48, 5.51, 7.0]
        compression = _make_compression(values)

        result = await analyzer.analyze(compression)
        anomalies = [h for h in result.hypotheses if "above" in h.statement]
        assert len(anomalies) == 1
        assert "USD/BRL" in anomalies[0].statement

    @pytest.mark.offline
    async def test_detects_rising_trend(self):
        analyzer = self._make_analyzer()
        values = [5.0, 5.1, 5.2, 5.3, 5.4]
        compression = _make_compression(values)

        result = await analyzer.analyze(compression)
        trend = [h for h in result.hypotheses if "rising" in h.statement.lower()]
        assert len(trend) >= 1

    @pytest.mark.offline
    async def test_detects_falling_trend(self):
        analyzer = self._make_analyzer()
        values = [5.5, 5.5, 5.4, 5.3, 5.2]
        compression = _make_compression(values)

        result = await analyzer.analyze(compression)
        trend = [h for h in result.hypotheses if "falling" in h.statement.lower()]
        assert len(trend) >= 1

    @pytest.mark.offline
    async def test_trend_confidence_ignores_the_size_of_the_move(self):
        analyzer = self._make_analyzer()
        result = await analyzer.analyze(_make_compression([5.0, 5.5, 6.0]))

        (trend,) = [h for h in result.hypotheses if "rising" in h.statement]
        assert trend.confidence == pytest.approx(0.5)
        assert "50% of the time" in trend.rationale

    @pytest.mark.offline
    async def test_detects_volatility_spike(self):
        analyzer = self._make_analyzer()
        # Stable then a sudden big jump
        values = [5.50, 5.51, 5.50, 5.52, 5.51, 6.20]
        compression = _make_compression(values)

        result = await analyzer.analyze(compression)
        vol = [h for h in result.hypotheses if "volatility" in h.statement.lower()]
        assert len(vol) == 1

    @pytest.mark.offline
    async def test_volatility_spike_confidence_cannot_exceed_what_the_window_supports(self):
        analyzer = self._make_analyzer()
        result = await analyzer.analyze(_make_compression([5.50, 5.51, 5.50, 5.52, 5.51, 6.20]))

        (spike,) = [h for h in result.hypotheses if "volatility" in h.statement.lower()]
        assert spike.confidence == pytest.approx(1 - 1 / 5)
        assert "conformal p-value 0.20" in spike.rationale

    @pytest.mark.offline
    async def test_volatility_spike_is_measured_against_the_sample_deviation(self):
        analyzer = self._make_analyzer()
        result = await analyzer.analyze(_make_compression([5.00, 5.05, 5.00, 5.05, 5.13]))

        assert [h for h in result.hypotheses if "volatility" in h.statement.lower()] == []


# ---------------------------------------------------------------------------
# Model (Scenario Engine)
# ---------------------------------------------------------------------------


class TestFinanceScenarioEngine:
    def _make_engine(self, **kwargs) -> FinanceScenarioEngine:
        return FinanceScenarioEngine(config=FinanceModelConfig(**kwargs))

    @pytest.mark.offline
    def test_model_config_defaults(self):
        cfg = FinanceModelConfig()
        assert cfg.exchange_moves_pct == [-12.5, -7.5, 0.0, 7.5, 12.5]
        assert cfg.selic_moves_pp == [-1.0, 0.0, 1.0]
        assert cfg.baseline_exchange == 5.75
        assert cfg.baseline_selic == 13.25

    @pytest.mark.offline
    async def test_generates_15_scenarios_plus_baseline(self):
        engine = self._make_engine()
        hr = _make_hypothesis_result(1)

        result = await engine.simulate(hr)

        assert len(result.scenarios) == 16
        assert result.baseline is not None
        assert result.baseline.name == "baseline (status quo)"

    @pytest.mark.offline
    async def test_baseline_uses_configured_values(self):
        engine = self._make_engine()
        hr = _make_hypothesis_result(1)

        result = await engine.simulate(hr)
        baseline = result.baseline

        assumptions = {a.variable: a.assumed_value for a in baseline.assumptions}
        assert assumptions["exchange_rate"] == pytest.approx(5.75)
        assert assumptions["selic_rate"] == pytest.approx(13.25)

    @pytest.mark.offline
    def test_cost_index_at_baseline(self):
        engine = self._make_engine()
        idx = engine._cost_index(5.75, 13.25)
        assert idx == pytest.approx(1.0)

    @pytest.mark.offline
    def test_cost_index_fx_impact(self):
        engine = self._make_engine(baseline_exchange=5.0)
        # 10% fx increase => cost_index = 1 + 0.1*0.6 = 1.06
        idx = engine._cost_index(5.5, engine.config.baseline_selic)
        assert idx == pytest.approx(1.06)

    @pytest.mark.offline
    def test_assess_risk_critical(self):
        engine = self._make_engine(baseline_exchange=5.0)
        # 20% deviation
        assert engine._assess_risk(6.0) == RiskLevel.CRITICAL

    @pytest.mark.offline
    def test_assess_risk_high(self):
        engine = self._make_engine(baseline_exchange=5.0)
        # ~12% deviation
        assert engine._assess_risk(5.6) == RiskLevel.HIGH

    @pytest.mark.offline
    def test_assess_risk_medium(self):
        engine = self._make_engine(baseline_exchange=5.0)
        # ~8% deviation
        assert engine._assess_risk(5.4) == RiskLevel.MEDIUM

    @pytest.mark.offline
    def test_assess_risk_low(self):
        engine = self._make_engine(baseline_exchange=5.0)
        # ~2% deviation
        assert engine._assess_risk(5.1) == RiskLevel.LOW

    @pytest.mark.offline
    def test_accepts_finance_config_as_fallback(self):
        engine = FinanceScenarioEngine(config=FinanceConfig())
        assert engine.config.baseline_exchange == 5.75

    @pytest.mark.offline
    async def test_scenario_names_default_grid_are_unique(self):
        result = await self._make_engine().simulate(_make_hypothesis_result(1))

        grid = [s.name for s in result.scenarios if s.scenario_id != result.baseline.scenario_id]
        assert len(grid) == 15
        assert len(set(grid)) == len(grid)

    @pytest.mark.offline
    async def test_scenario_names_below_baseline_never_strengthen(self):
        hr = HypothesisResult(
            hypotheses=[_make_hypothesis()],
            states_analyzed=4,
            context={"exchange_rate": 6.30},
        )

        result = await self._make_engine().simulate(hr)

        below = [s for s in result.scenarios if s.projected_outcome["exchange_rate"] < 6.30]
        assert len(below) == 6
        assert all("strengthens" not in s.name for s in below)

    @pytest.mark.offline
    async def test_finance_grid_follows_observed_rate(self):
        context = {"exchange_rate": 6.30, "selic_rate": 13.75}

        result = await self._make_engine().simulate(_history_result({}, context))

        moves = (-12.5, -7.5, 0.0, 7.5, 12.5)
        assert {s.projected_outcome["exchange_rate"] for s in result.scenarios} == {
            round(6.30 * (1 + move / 100), 4) for move in moves
        }
        assert {s.projected_outcome["selic_rate"] for s in result.scenarios} == {
            12.75,
            13.75,
            14.75,
        }

    @pytest.mark.offline
    def test_finance_model_config_absolute_grid_names_are_rejected(self):
        with pytest.raises(ValidationError, match="exchange_scenarios"):
            FinanceModelConfig(exchange_scenarios=[5.0, 5.5])

    @pytest.mark.offline
    async def test_finance_baseline_probability_is_the_no_move_share(self):
        rates = _series_from_changes(TEN, 5.0)
        hr = _history_result({"exchange_rate": rates}, {"exchange_rate": rates[-1]})

        result = await self._make_engine().simulate(hr)

        base = result.baseline.projected_outcome
        by_move = {
            (
                round(s.projected_outcome["exchange_rate"] / base["exchange_rate"] - 1, 3),
                s.projected_outcome["selic_rate"] - base["selic_rate"],
            ): s.probability
            for s in _grid(result)
        }
        assert result.baseline.probability == pytest.approx((6 + 1 / 3) / 11, abs=1e-6)
        assert by_move[(0.0, 0.0)] == pytest.approx((6 + 1 / 3) / 11, abs=1e-6)
        assert by_move[(-0.075, 0.0)] == pytest.approx((2 + 1 / 3) / 11, abs=1e-6)
        assert by_move[(0.075, 0.0)] == pytest.approx((2 + 1 / 3) / 11, abs=1e-6)

    @pytest.mark.offline
    async def test_finance_probabilities_follow_past_move_frequency(self):
        rates = _series_from_changes(TEN, 5.0)

        result = await self._make_engine().simulate(_history_result({"exchange_rate": rates}))

        base = result.baseline.projected_outcome["exchange_rate"]
        grid = _grid(result)
        up = [s for s in grid if s.projected_outcome["exchange_rate"] > base * 1.05]
        down = [s for s in grid if s.projected_outcome["exchange_rate"] < base * 0.95]
        assert {s.probability_method for s in result.scenarios} == {"historical_frequency_centered"}
        assert sum(s.probability for s in grid) == pytest.approx(1.0)
        assert sum(s.probability for s in up) == pytest.approx((2 + 1 / 3) / 11, abs=1e-6)
        assert sum(s.probability for s in down) == pytest.approx((2 + 1 / 3) / 11, abs=1e-6)

    @pytest.mark.offline
    async def test_finance_probabilities_without_selic_history_stay_on_baseline_selic(self):
        rates = _series_from_changes(TEN, 5.0)

        result = await self._make_engine().simulate(_history_result({"exchange_rate": rates}))

        off_baseline = [s for s in result.scenarios if s.projected_outcome["selic_rate"] != 13.25]
        assert off_baseline
        assert all(s.probability == 0 for s in off_baseline)

    @pytest.mark.offline
    async def test_finance_probabilities_split_by_selic_history(self):
        history = {
            "exchange_rate": _series_from_changes(TEN, 5.0),
            "selic_rate": [13.25] * 6 + [14.25] * 6,
        }
        engine = self._make_engine()

        result = await engine.simulate(_history_result(history, {"selic_rate": 14.25}))

        by_selic: dict[float, float] = {}
        for scenario in _grid(result):
            selic = scenario.projected_outcome["selic_rate"]
            by_selic[selic] = by_selic.get(selic, 0.0) + scenario.probability
        assert by_selic == {
            13.25: pytest.approx(0.0),
            14.25: pytest.approx(0.8),
            15.25: pytest.approx(0.2),
        }

    @pytest.mark.offline
    async def test_finance_probabilities_short_history_keep_grid_weights(self):
        rates = _series_from_changes(TEN, 5.0)

        short = await self._make_engine().simulate(_history_result({"exchange_rate": rates[:9]}))
        unseen = await self._make_engine().simulate(_history_result({}))
        enough = await self._make_engine().simulate(_history_result({"exchange_rate": rates[:10]}))

        assert {s.probability_method for s in short.scenarios} == {"inverse_distance_to_baseline"}
        assert [s.probability for s in short.scenarios] == [s.probability for s in unseen.scenarios]
        assert {s.probability_method for s in enough.scenarios} == {"historical_frequency_centered"}

    @pytest.mark.offline
    async def test_finance_interval_scales_projection_by_empirical_quantiles(self):
        rates = _series_from_changes(TEN, 5.0)

        result = await self._make_engine().simulate(_history_result({"exchange_rate": rates}))

        for scenario in result.scenarios:
            (rate,) = [
                a.assumed_value for a in scenario.assumptions if a.variable == "exchange_rate"
            ]
            assert scenario.interval_method == "empirical_quantiles_centered"
            assert scenario.confidence_interval == pytest.approx(
                (rate * 0.94, rate * 1.06), abs=1e-4
            )

    @pytest.mark.offline
    async def test_finance_interval_short_history_is_fixed_volatility(self):
        rates = _series_from_changes(TEN, 5.0)

        result = await self._make_engine().simulate(_history_result({"exchange_rate": rates[:9]}))

        for scenario in result.scenarios:
            (rate,) = [
                a.assumed_value for a in scenario.assumptions if a.variable == "exchange_rate"
            ]
            assert scenario.interval_method == "fixed_volatility"
            assert scenario.confidence_interval == pytest.approx(
                (rate * 0.92, rate * 1.08), abs=1e-4
            )


# ---------------------------------------------------------------------------
# Action (Decision Emitter)
# ---------------------------------------------------------------------------


class TestFinanceActionEmitter:
    def _make_emitter(self, **kwargs) -> FinanceActionEmitter:
        return FinanceActionEmitter(config=FinanceConfig(**kwargs))

    def _make_simulation(
        self,
        baseline_rate: float,
        scenario_rates: list[tuple[str, float, float, RiskLevel]],
    ) -> SimulationResult:
        """Build a SimulationResult with a baseline and extra scenarios.

        scenario_rates: list of (name, exchange_rate, probability, risk_level).
        """
        source_ids = [uuid4()]
        baseline = Scenario(
            name="baseline (status quo)",
            description="Baseline",
            assumptions=[
                Assumption(
                    variable="exchange_rate",
                    assumed_value=baseline_rate,
                    justification="Current",
                ),
            ],
            projected_outcome={
                "exchange_rate": baseline_rate,
                "selic_rate": 13.25,
                "cost_index": 1.0,
            },
            confidence_interval=(baseline_rate * 0.92, baseline_rate * 1.08),
            probability=0.5,
            risk_level=RiskLevel.MEDIUM,
            sensitivity={"exchange_rate": 0.6, "selic_rate": 0.4},
            source_hypotheses=source_ids,
        )

        scenarios = [baseline]
        for name, rate, prob, risk in scenario_rates:
            cost_index = 1.0 + (rate - baseline_rate) / baseline_rate * 0.6
            scenarios.append(
                Scenario(
                    name=name,
                    description=f"Scenario {name}",
                    assumptions=[
                        Assumption(
                            variable="exchange_rate",
                            assumed_value=rate,
                            justification="Test",
                        ),
                    ],
                    projected_outcome={
                        "exchange_rate": rate,
                        "selic_rate": 13.25,
                        "cost_index": round(cost_index, 4),
                    },
                    confidence_interval=(rate * 0.92, rate * 1.08),
                    probability=prob,
                    risk_level=risk,
                    sensitivity={"exchange_rate": 0.6},
                    source_hypotheses=source_ids,
                )
            )

        return SimulationResult(scenarios=scenarios, baseline=baseline)

    @pytest.mark.offline
    async def test_filter_usd_strengthens(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_rate=5.75,
            scenario_rates=[
                ("big-up", 6.5, 0.4, RiskLevel.HIGH),
                ("small-up", 5.85, 0.4, RiskLevel.LOW),
            ],
        )

        upside = emitter._filter_usd_strengthens(sim)
        assert len(upside) == 1
        assert upside[0].name == "big-up"

    @pytest.mark.offline
    async def test_filter_usd_weakens(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_rate=5.75,
            scenario_rates=[
                ("big-down", 5.0, 0.4, RiskLevel.HIGH),
                ("small-down", 5.6, 0.4, RiskLevel.MEDIUM),
                ("low-risk-down", 5.0, 0.4, RiskLevel.LOW),
            ],
        )

        downside = emitter._filter_usd_weakens(sim)
        assert len(downside) == 1
        assert downside[0].name == "big-down"

    @pytest.mark.offline
    async def test_build_hold_when_no_signals(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_rate=5.75,
            scenario_rates=[
                ("flat-a", 5.80, 0.4, RiskLevel.LOW),
                ("flat-b", 5.70, 0.4, RiskLevel.LOW),
            ],
        )

        result = await emitter.decide(sim)
        assert len(result.decisions) == 1
        dec = result.decisions[0]
        assert dec.decision_type == DecisionType.REPORT
        assert "No actionable" in dec.title

    @pytest.mark.offline
    async def test_hold_confidence_is_the_probability_of_no_move(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_rate=5.75,
            scenario_rates=[
                ("down", 5.0, 0.02, RiskLevel.HIGH),
                ("flat", 5.75, 0.98, RiskLevel.LOW),
            ],
        )

        result = await emitter.decide(sim)
        assert [d.decision_type for d in result.decisions] == [DecisionType.REPORT]
        assert result.decisions[0].confidence == pytest.approx(0.98)

    @pytest.mark.offline
    async def test_unlikely_scenarios_act_together_when_their_sum_is_likely(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_rate=5.75,
            scenario_rates=[
                ("down-a", 5.0, 0.15, RiskLevel.HIGH),
                ("down-b", 5.2, 0.15, RiskLevel.MEDIUM),
                ("flat", 5.75, 0.7, RiskLevel.LOW),
            ],
        )

        result = await emitter.decide(sim)
        alerts = [d for d in result.decisions if d.decision_type == DecisionType.ALERT]
        assert len(alerts) == 2
        assert all(d.confidence == pytest.approx(0.3) for d in alerts)

    @pytest.mark.offline
    async def test_falling_cost_warning_holds_only_for_a_fall(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_rate=5.75,
            scenario_rates=[
                ("down-a", 5.0, 0.2, RiskLevel.HIGH),
                ("down-b", 4.9, 0.2, RiskLevel.HIGH),
                ("flat", 5.75, 0.6, RiskLevel.LOW),
            ],
        )

        result = await emitter.decide(sim)
        warnings = [d for d in result.decisions if d.decision_type == DecisionType.TRIGGER]

        assert len(warnings) == 2
        for warning in warnings:
            (condition,) = warning.conditions
            assert condition.holds(-6.0)
            assert not condition.holds(0.0)

    @pytest.mark.offline
    async def test_finance_action_heuristic_weights_issue_report(self):
        engine = FinanceScenarioEngine(FinanceModelConfig())
        simulation = await engine.simulate(_make_hypothesis_result())

        result = await self._make_emitter().decide(simulation)

        (decision,) = result.decisions
        assert decision.decision_type == DecisionType.REPORT
        assert decision.title.startswith("Not enough history")
        assert decision.confidence == 0.5

    @pytest.mark.offline
    def test_exchange_alert_threshold_constant(self):
        assert EXCHANGE_ALERT_THRESHOLD_PCT == 5.0

    @pytest.mark.offline
    async def test_finance_decisions_one_move_in_ten_alerts_exposure_only(self):
        result = await _decisions_from_changes(ONE_IN_TEN)

        assert _decision_kinds(result) == {(DecisionType.ALERT, "Exposure alert"): 6}
        assert [d.confidence for d in result.decisions] == pytest.approx(
            [(1 + 1 / 3) / 11] * 6, abs=1e-4
        )

    @pytest.mark.offline
    async def test_finance_decisions_two_moves_in_ten_hedge_and_alert(self):
        result = await _decisions_from_changes(TEN)

        assert _decision_kinds(result) == {
            (DecisionType.RECOMMENDATION, "Hedge recommendation"): 6,
            (DecisionType.ALERT, "Exposure alert"): 6,
        }
        assert [d.confidence for d in result.decisions] == pytest.approx(
            [(2 + 1 / 3) / 11] * 12, abs=1e-4
        )

    @pytest.mark.offline
    async def test_finance_decisions_move_beyond_ten_percent_warns_cost(self):
        result = await _decisions_from_changes(BIG)

        assert _decision_kinds(result) == {
            (DecisionType.ALERT, "Exposure alert"): 6,
            (DecisionType.TRIGGER, "Cost impact warning"): 4,
        }
        alerts = [d.confidence for d in result.decisions if d.decision_type == DecisionType.ALERT]
        warnings = [
            d.confidence for d in result.decisions if d.decision_type == DecisionType.TRIGGER
        ]
        assert alerts == pytest.approx([(1 + 1 / 3) / 11] * 6, abs=1e-4)
        assert warnings == pytest.approx([1 / 11] * 4, abs=1e-4)

    @pytest.mark.offline
    async def test_finance_hold_without_moves_beyond_the_margin_stays_below_certainty(self):
        result = await _decisions_from_changes(QUIET)

        (decision,) = result.decisions
        assert decision.decision_type == DecisionType.REPORT
        assert decision.confidence == pytest.approx(1 - 2 * (1 / 3) / 11, abs=1e-4)
        assert decision.confidence < 1

    @pytest.mark.offline
    async def test_finance_hedge_min_probability_is_configurable(self):
        result = await _decisions_from_changes(TEN, FinanceConfig(hedge_min_probability=0.25))

        assert _decision_kinds(result) == {(DecisionType.ALERT, "Exposure alert"): 6}

    @pytest.mark.offline
    async def test_finance_threshold_met_by_split_shares(self):
        sim = self._make_simulation(
            baseline_rate=5.0,
            scenario_rates=[(f"down-{i}", 4.6, 0.008333, RiskLevel.MEDIUM) for i in range(6)],
        )

        emitter = self._make_emitter(exposure_alert_min_probability=0.05)

        result = await emitter.decide(sim)

        assert _decision_kinds(result) == {(DecisionType.ALERT, "Exposure alert"): 6}
        assert [d.confidence for d in result.decisions] == [0.05] * 6

    @pytest.mark.offline
    @pytest.mark.parametrize(("n", "confidence"), [(24, 0.04), (25, 0.0385)])
    async def test_cost_warning_one_large_move_in_default_window_warns(self, n, confidence):
        result = await _decisions_from_changes([0.13] + [0.0] * (n - 1))

        assert _decision_kinds(result) == {(DecisionType.TRIGGER, "Cost impact warning"): 2}
        assert [d.confidence for d in result.decisions] == pytest.approx([confidence] * 2, abs=1e-4)

    @pytest.mark.offline
    async def test_exposure_alert_one_fall_alerts_in_longer_window(self):
        result = await _decisions_from_changes([-0.07] + [0.0] * 25)

        assert _decision_kinds(result) == {(DecisionType.ALERT, "Exposure alert"): 6}
        assert [d.confidence for d in result.decisions] == pytest.approx([0.0494] * 6, abs=1e-4)

    @pytest.mark.offline
    @pytest.mark.parametrize(("n", "confidence"), [(24, 0.0533), (25, 0.0513)])
    async def test_exposure_alert_one_fall_in_default_window_alerts(self, n, confidence):
        result = await _decisions_from_changes([-0.07] + [0.0] * (n - 1))

        assert _decision_kinds(result) == {(DecisionType.ALERT, "Exposure alert"): 6}
        assert [d.confidence for d in result.decisions] == pytest.approx([confidence] * 6, abs=1e-4)

    @pytest.mark.offline
    async def test_exposure_alert_side_never_seen_does_not_alert(self):
        result = await _decisions_from_changes([0.0] * 8)

        (decision,) = result.decisions
        assert decision.decision_type == DecisionType.REPORT
        assert decision.confidence == pytest.approx(0.9259, abs=1e-4)

    @pytest.mark.offline
    @pytest.mark.parametrize(
        ("n", "hold_confidence", "hedge_confidence"), [(24, 0.8533, 0.1733), (25, 0.859, 0.1667)]
    )
    async def test_hedge_needs_four_rises_in_default_window(
        self, n, hold_confidence, hedge_confidence
    ):
        three = await _decisions_from_changes([0.07] * 3 + [0.0] * (n - 3))
        four = await _decisions_from_changes([0.07] * 4 + [0.0] * (n - 4))

        (hold,) = three.decisions
        assert hold.decision_type == DecisionType.REPORT
        assert hold.confidence == pytest.approx(hold_confidence, abs=1e-4)
        assert _decision_kinds(four) == {(DecisionType.RECOMMENDATION, "Hedge recommendation"): 6}
        assert [d.confidence for d in four.decisions] == pytest.approx(
            [hedge_confidence] * 6, abs=1e-4
        )


# ---------------------------------------------------------------------------
# Monitor
# ---------------------------------------------------------------------------


class TestFinanceMonitor:
    def _make_monitor(self, **kwargs) -> FinanceMonitor:
        return FinanceMonitor(config=FinanceConfig(**kwargs))

    def _make_decision_object(
        self,
        *,
        conditions: list[Condition] | None = None,
    ) -> DecisionObject:
        source_id = uuid4()
        return DecisionObject(
            decision_type=DecisionType.ALERT,
            title="Test alert",
            recommendation="Test recommendation",
            conditions=conditions
            if conditions is not None
            else [
                Condition(
                    description="Exchange rate deviation",
                    metric="exchange_rate_deviation_pct",
                    operator="gt",
                    threshold=5.0,
                    window="14 days",
                ),
            ],
            drivers=[
                DecisionDriver(
                    name="exchange_rate",
                    weight=0.6,
                    description="exchange_rate = 5.75",
                ),
            ],
            confidence=0.6,
            risk_level=RiskLevel.HIGH,
            cost_of_error=CostOfError(
                false_positive="Unnecessary hedge",
                false_negative="Unhedged FX loss",
            ),
            source_scenarios=[source_id],
        )

    @pytest.mark.offline
    def test_decisions_stay_pending_without_observed_outcome(self):
        monitor = self._make_monitor()
        dec = self._make_decision_object()

        scorecard = monitor._evaluate_decision(dec, [])

        assert scorecard.decision_id == dec.decision_id
        assert scorecard.decision_outcome == "pending"
        assert scorecard.predictions_vs_reality == []

    @pytest.mark.offline
    async def test_finance_monitor_drift_reaches_scorecards(self, monkeypatch):
        degradation = SourceDegradation(
            source_id="bcb-ptax",
            previous_reliability=1.0,
            current_reliability=0.3,
            reason="BCB PTAX drift check failed: timeout",
        )
        monitor = self._make_monitor()

        async def _one_degradation() -> list[SourceDegradation]:
            return [degradation]

        monkeypatch.setattr(monitor, "_check_source_drift", _one_degradation)
        decisions = DecisionResult(decisions=[self._make_decision_object() for _ in range(3)])

        feedback = await monitor.evaluate(decisions)

        assert [sc.source_degradations for sc in feedback.scorecards] == [[degradation]] * 3
        assert feedback.sources_updated == 1
        buf = StringIO()
        render_track_record(feedback, Console(file=buf, width=120))
        assert "Source Issues" in buf.getvalue()
        assert "1 degradation" in buf.getvalue()


# ---------------------------------------------------------------------------
# Cross-cutting: 5 coherence improvements
# ---------------------------------------------------------------------------


class TestFinanceCoherenceImprovements:
    """Tests for context, probability_method, aggregation_methods, priority, accuracy_trend."""

    @pytest.mark.offline
    async def test_analyzer_populates_context(self):
        analyzer = FinanceAnalyzer(config=FinanceConfig())
        compression = _make_compression([5.50, 5.52, 5.48, 5.51, 5.49])
        result = await analyzer.analyze(compression)

        assert "exchange_rate" in result.context
        assert result.context["exchange_rate"] == pytest.approx(5.49)

    @pytest.mark.offline
    async def test_finance_analyzer_history_carries_observed_signals(self):
        rates = [5.50, 5.52, 5.48, 5.51, 5.49]
        analyzer = FinanceAnalyzer(config=FinanceConfig())

        result = await analyzer.analyze(_make_compression(rates))

        assert result.history == {"exchange_rate": rates}
        assert result.context == {"exchange_rate": rates[-1]}

    @pytest.mark.offline
    async def test_model_anchors_baseline_from_context(self):
        engine = FinanceScenarioEngine(config=FinanceModelConfig())
        hr = HypothesisResult(
            hypotheses=[_make_hypothesis()],
            states_analyzed=4,
            context={"exchange_rate": 5.24, "selic_rate": 14.75},
        )

        result = await engine.simulate(hr)
        baseline = result.baseline

        assumptions = {a.variable: a.assumed_value for a in baseline.assumptions}
        assert assumptions["exchange_rate"] == pytest.approx(5.24)
        assert assumptions["selic_rate"] == pytest.approx(14.75)

    @pytest.mark.offline
    async def test_baseline_labels_levels_from_context_as_observed(self):
        engine = FinanceScenarioEngine(config=FinanceModelConfig())
        hr = _history_result({}, {"exchange_rate": 5.24, "selic_rate": 14.75})

        result = await engine.simulate(hr)

        labels = {a.variable: a.justification for a in result.baseline.assumptions}
        assert labels == {
            "exchange_rate": "Observed exchange rate",
            "selic_rate": "Observed SELIC rate",
        }

    @pytest.mark.offline
    async def test_baseline_labels_selic_not_collected_as_configured(self):
        engine = FinanceScenarioEngine(config=FinanceModelConfig())
        hr = _history_result({}, {"exchange_rate": 5.24})

        result = await engine.simulate(hr)

        labels = {a.variable: a.justification for a in result.baseline.assumptions}
        assert labels == {
            "exchange_rate": "Observed exchange rate",
            "selic_rate": "Configured SELIC rate (not collected)",
        }
        assert "Current" not in result.baseline.description

    @pytest.mark.offline
    async def test_baseline_labels_exchange_not_collected_as_configured(self):
        engine = FinanceScenarioEngine(config=FinanceModelConfig())

        result = await engine.simulate(_history_result({}, {"selic_rate": 14.75}))

        labels = {a.variable: a.justification for a in result.baseline.assumptions}
        assert labels["exchange_rate"] == "Configured exchange rate (not collected)"

    @pytest.mark.offline
    async def test_model_uses_default_baseline_without_context(self):
        engine = FinanceScenarioEngine(config=FinanceModelConfig())
        hr = _make_hypothesis_result(1)

        result = await engine.simulate(hr)
        baseline = result.baseline

        assumptions = {a.variable: a.assumed_value for a in baseline.assumptions}
        assert assumptions["exchange_rate"] == pytest.approx(5.75)

    @pytest.mark.offline
    async def test_scenarios_have_probability_method(self):
        engine = FinanceScenarioEngine(config=FinanceModelConfig())
        hr = _make_hypothesis_result(1)

        result = await engine.simulate(hr)

        assert {s.probability_method for s in result.scenarios} == {"inverse_distance_to_baseline"}

    @pytest.mark.offline
    async def test_scenario_probabilities_sum_to_one(self):
        engine = FinanceScenarioEngine(config=FinanceModelConfig())
        result = await engine.simulate(_make_hypothesis_result(1))

        grid = [s for s in result.scenarios if s.scenario_id != result.baseline.scenario_id]
        assert sum(s.probability for s in grid) == pytest.approx(1.0, abs=1e-3)
        assert max(s.probability for s in grid) <= result.baseline.probability

    @pytest.mark.offline
    async def test_baseline_far_from_the_grid_keeps_a_valid_probability(self):
        engine = FinanceScenarioEngine(config=FinanceModelConfig(baseline_selic=0.05))
        result = await engine.simulate(_make_hypothesis_result(1))

        grid = [s for s in result.scenarios if s.scenario_id != result.baseline.scenario_id]
        assert result.baseline.probability == max(s.probability for s in grid)

    @pytest.mark.offline
    async def test_decisions_have_priority_and_sorted(self):
        emitter = FinanceActionEmitter(config=FinanceConfig())
        source_ids = [uuid4()]
        baseline = Scenario(
            name="baseline (status quo)",
            description="Baseline",
            assumptions=[
                Assumption(
                    variable="exchange_rate",
                    assumed_value=5.75,
                    justification="Current",
                ),
            ],
            projected_outcome={
                "exchange_rate": 5.75,
                "cost_index": 1.0,
            },
            confidence_interval=(5.29, 6.21),
            probability=0.5,
            risk_level=RiskLevel.MEDIUM,
            sensitivity={"exchange_rate": 0.6},
            source_hypotheses=source_ids,
        )
        high_risk = Scenario(
            name="big-up",
            description="Big up",
            assumptions=[
                Assumption(
                    variable="exchange_rate",
                    assumed_value=6.5,
                    justification="Test",
                ),
            ],
            projected_outcome={
                "exchange_rate": 6.5,
                "cost_index": 1.08,
            },
            confidence_interval=(5.98, 7.02),
            probability=0.5,
            risk_level=RiskLevel.HIGH,
            sensitivity={"exchange_rate": 0.6},
            source_hypotheses=source_ids,
        )
        low_risk = Scenario(
            name="small-up",
            description="Small up",
            assumptions=[
                Assumption(
                    variable="exchange_rate",
                    assumed_value=6.2,
                    justification="Test",
                ),
            ],
            projected_outcome={
                "exchange_rate": 6.2,
                "cost_index": 1.05,
            },
            confidence_interval=(5.70, 6.70),
            probability=0.5,
            risk_level=RiskLevel.MEDIUM,
            sensitivity={"exchange_rate": 0.6},
            source_hypotheses=source_ids,
        )
        sim = SimulationResult(
            scenarios=[baseline, high_risk, low_risk],
            baseline=baseline,
        )

        result = await emitter.decide(sim)
        for dec in result.decisions:
            assert dec.priority >= 0
        priorities = [d.priority for d in result.decisions]
        assert priorities == sorted(priorities, reverse=True)

    @pytest.mark.offline
    def test_monitor_accuracy_trend(self):
        monitor = FinanceMonitor(config=FinanceConfig())

        dec = DecisionObject(
            decision_type=DecisionType.ALERT,
            title="Test",
            recommendation="Test",
            conditions=[
                Condition(
                    description="Test",
                    metric="m1",
                    operator="gt",
                    threshold=5.0,
                    window="14 days",
                ),
            ],
            drivers=[
                DecisionDriver(
                    name="x",
                    weight=0.5,
                    description="x",
                ),
            ],
            confidence=0.6,
            risk_level=RiskLevel.HIGH,
            cost_of_error=CostOfError(
                false_positive="fp",
                false_negative="fn",
            ),
            source_scenarios=[uuid4()],
        )

        sc = monitor._evaluate_decision(dec, [])
        assert monitor._compute_accuracy_trend([sc]) == []


# ---------------------------------------------------------------------------
# Sample (bundled BCB snapshot)
# ---------------------------------------------------------------------------


class TestFinanceSample:
    @pytest.mark.offline
    async def test_sample_covers_april_to_september_2026(self):
        collector = BCBCollector(FinanceConfig(sample=True, indicators=["usd_brl", "selic"]))

        result = await collector.collect()

        days = sorted({event.timestamp.date() for event in result.events})
        assert days[0] == date(2026, 4, 1)
        assert days[-1] == date(2026, 9, 30)

    @pytest.mark.offline
    async def test_sample_pipeline_runs_without_network(self, monkeypatch):
        def _no_network(*_args, **_kwargs):
            raise AssertionError("sample run opened an httpx.AsyncClient")

        monkeypatch.setattr(httpx, "AsyncClient", _no_network)
        config = FinanceConfig(sample=True)
        pipeline = Pipeline(
            collector=BCBCollector(config),
            processor=FinanceProcessor(config),
            analyzer=FinanceAnalyzer(config),
            model=FinanceScenarioEngine(FinanceModelConfig()),
            action=FinanceActionEmitter(config),
            monitor=FinanceMonitor(config),
        )

        result = await pipeline.run()

        assert result.success, result.error
        assert len(result.collection.events) > 0
        assert result.feedback.sources_updated == 0

    @pytest.mark.offline
    async def test_sample_selic_matches_published_meta_selic(self):
        collector = BCBCollector(FinanceConfig(sample=True, indicators=["selic"]))

        result = await collector.collect()

        selic = {e.data["data_referencia"]: e.data["valor"] for e in result.events}
        assert selic["01/09/2026"] == pytest.approx(14.00)
        assert selic["17/09/2026"] == pytest.approx(13.75)
