"""Unit tests for agro plugin stages: config, analyzer, model, action, monitor."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from uuid import uuid4

import pytest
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
from universal_gear.plugins.agro.action import (
    MARGIN_ALERT_THRESHOLD_PCT,
    AgroActionEmitter,
)
from universal_gear.plugins.agro.analyzer import (
    MIN_STATES_FOR_ANALYSIS,
    AgroAnalyzer,
)
from universal_gear.plugins.agro.config import (
    COMMODITY_CANONICAL_UNIT,
    COMMODITY_UNITS,
    SACA_60KG_TO_TON,
    AgroConfig,
)
from universal_gear.plugins.agro.model import (
    AgroModelConfig,
    AgroScenarioEngine,
)
from universal_gear.plugins.agro.monitor import (
    AgroMonitor,
)

NOW = datetime(2024, 6, 15, 12, 0, 0, tzinfo=UTC)


def _make_state(
    price: float,
    week_offset: int = 0,
    domain: str = "agro",
) -> MarketState:
    """Build a MarketState with a single price signal."""
    base = NOW
    return MarketState(
        domain=domain,
        period_start=base + timedelta(weeks=week_offset),
        period_end=base + timedelta(weeks=week_offset + 1),
        granularity=Granularity.WEEKLY,
        signals=[SignalValue(name="price", value=price, unit="BRL/sc60kg")],
        lineage=[uuid4()],
        source_reliability=0.9,
    )


def _make_compression(prices: list[float]) -> CompressionResult:
    """Build a CompressionResult from a list of prices."""
    states = [_make_state(p, week_offset=i) for i, p in enumerate(prices)]
    return CompressionResult(
        states=states,
        records_consumed=len(prices) * 7,
        records_produced=len(prices),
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
                metric="price_deviation_std",
                operator="gt",
                threshold=1.5,
                description="Price deviation persists",
            ),
        ],
        falsification_criteria=[
            ValidationCriterion(
                metric="price_deviation_std",
                operator="between",
                threshold=(-1.0, 1.0),
                description="Price returns within 1 std dev",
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


def _series_from_changes(changes: list[float], start: float) -> list[float]:
    values = [start, start]
    for change in changes:
        values.append(values[-2] * (1 + change))
    return values


def _price_history_result(price: float, history: list[float]) -> HypothesisResult:
    """Build a HypothesisResult carrying an observed price and its weekly history."""
    return HypothesisResult(
        hypotheses=[_make_hypothesis()],
        states_analyzed=len(history),
        context={"price": price},
        history={"price": history},
    )


class TestAgroConfig:
    @pytest.mark.offline
    def test_default_commodity(self):
        cfg = AgroConfig()
        assert cfg.commodity == "soja"

    @pytest.mark.offline
    def test_default_region_is_none(self):
        cfg = AgroConfig()
        assert cfg.region is None

    @pytest.mark.offline
    def test_default_window_is_26_weeks(self):
        cfg = AgroConfig()
        window = date.fromisoformat(cfg.date_end) - date.fromisoformat(cfg.date_start)
        assert window == timedelta(weeks=26)

    @pytest.mark.offline
    def test_saca_60kg_to_ton_constant(self):
        expected = 1000 / 60
        assert pytest.approx(expected) == SACA_60KG_TO_TON

    @pytest.mark.offline
    def test_commodity_units_soja(self):
        assert COMMODITY_UNITS["soja"] == "BRL/sc60kg"

    @pytest.mark.offline
    def test_commodity_canonical_unit_soja(self):
        assert COMMODITY_CANONICAL_UNIT["soja"] == "BRL/ton"

    @pytest.mark.offline
    def test_commodity_units_all_present(self):
        for key in COMMODITY_CANONICAL_UNIT:
            assert key in COMMODITY_UNITS

    @pytest.mark.offline
    def test_agro_config_min_probability_defaults(self):
        cfg = AgroConfig()
        assert cfg.opportunity_min_probability == 0.15
        assert cfg.downside_min_probability == 0.15


class TestAgroAnalyzer:
    def _make_analyzer(self, **kwargs) -> AgroAnalyzer:
        return AgroAnalyzer(config=AgroConfig(**kwargs))

    @pytest.mark.offline
    async def test_returns_null_hypothesis_when_insufficient_data(self):
        """With fewer than MIN_STATES, analyze returns only a null hypothesis."""
        analyzer = self._make_analyzer()
        compression = _make_compression([100.0, 101.0])
        assert len(compression.states) < MIN_STATES_FOR_ANALYSIS

        result = await analyzer.analyze(compression)
        assert len(result.hypotheses) == 1
        assert "within normal range" in result.hypotheses[0].statement

    @pytest.mark.offline
    async def test_returns_empty_when_std_zero(self):
        """All identical prices produce std==0, so no deviation is flagged."""
        analyzer = self._make_analyzer()
        compression = _make_compression([100.0, 100.0, 100.0, 100.0, 100.0])

        result = await analyzer.analyze(compression)
        deviations = [h for h in result.hypotheses if "std dev" in h.statement.lower()]
        assert deviations == []

    @pytest.mark.offline
    async def test_check_price_deviation_detects_high_deviation(self):
        """A large spike in the last price should exceed DEVIATION_THRESHOLD."""
        analyzer = self._make_analyzer()
        prices = [100.0, 102.0, 98.0, 101.0, 200.0]
        compression = _make_compression(prices)

        result = await analyzer.analyze(compression)
        deviations = [h for h in result.hypotheses if "above" in h.statement]
        assert len(deviations) == 1
        assert "above recent mean" in deviations[0].statement

    @pytest.mark.offline
    async def test_below_mean_hypothesis_is_confirmed_only_by_a_drop(self):
        analyzer = self._make_analyzer()
        compression = _make_compression([100.0, 102.0, 98.0, 101.0, 50.0])

        result = await analyzer.analyze(compression)
        (hypothesis,) = [h for h in result.hypotheses if "below" in h.statement]

        assert hypothesis.evaluate({"price_deviation_std": -2.0}) == HypothesisStatus.CONFIRMED
        assert hypothesis.evaluate({"price_deviation_std": 1.2}) == HypothesisStatus.PENDING

    @pytest.mark.offline
    async def test_deviation_confidence_counts_earlier_periods_that_strayed_as_far(self):
        analyzer = self._make_analyzer()
        prices = [100.0, 110.0, 200.0, 120.0, 130.0, 250.0]
        result = await analyzer.analyze(_make_compression(prices))

        (hypothesis,) = [h for h in result.hypotheses if "std devs" in h.statement]
        assert "3.0 std devs above" in hypothesis.statement
        assert hypothesis.confidence == pytest.approx(1 - 2 / 4)
        assert "walk-forward p-value 0.50" in hypothesis.rationale

    @pytest.mark.offline
    async def test_normal_range_hypothesis_is_rejected_by_a_drop(self):
        analyzer = self._make_analyzer()
        result = await analyzer.analyze(_make_compression([100.0, 101.0]))

        (hypothesis,) = result.hypotheses
        assert hypothesis.evaluate({"price_deviation_std": -2.0}) == HypothesisStatus.REJECTED

    @pytest.mark.offline
    async def test_normal_range_confidence_is_the_walk_forward_coverage(self):
        analyzer = self._make_analyzer()
        prices = [100.0, 102.0, 101.0, 102.8, 110.0, 104.0, 105.0]
        result = await analyzer.analyze(_make_compression(prices))

        (hypothesis,) = result.hypotheses
        assert "within normal range" in hypothesis.statement
        assert hypothesis.confidence == pytest.approx(0.6)
        assert "in 3 of 5 periods (60%)" in hypothesis.rationale

    @pytest.mark.offline
    async def test_normal_range_confidence_with_too_few_states_is_even(self):
        analyzer = self._make_analyzer()
        result = await analyzer.analyze(_make_compression([100.0, 101.0]))

        (hypothesis,) = result.hypotheses
        assert hypothesis.confidence == 0.5
        assert "Too few states to measure" in hypothesis.rationale

    @pytest.mark.offline
    async def test_check_price_trend_rising(self):
        """Consistently rising prices over last 3 periods should be detected."""
        analyzer = self._make_analyzer()
        prices = [100.0, 101.0, 102.0, 103.0, 104.0]
        compression = _make_compression(prices)

        result = await analyzer.analyze(compression)
        trend = [h for h in result.hypotheses if "rising" in h.statement.lower()]
        assert len(trend) == 1

    @pytest.mark.offline
    async def test_check_price_trend_falling(self):
        """Consistently falling prices over last 3 periods should be detected."""
        analyzer = self._make_analyzer()
        prices = [100.0, 100.0, 99.0, 98.0, 97.0]
        compression = _make_compression(prices)

        result = await analyzer.analyze(compression)
        trend = [h for h in result.hypotheses if "falling" in h.statement.lower()]
        assert len(trend) == 1

    @pytest.mark.offline
    async def test_trend_confidence_ignores_the_size_of_the_move(self):
        analyzer = self._make_analyzer()
        result = await analyzer.analyze(_make_compression([100.0, 120.0, 150.0]))

        (trend,) = [h for h in result.hypotheses if "rising" in h.statement]
        assert trend.confidence == pytest.approx(0.5)
        assert "50% of the time" in trend.rationale


class TestAgroScenarioEngine:
    def _make_engine(self, **kwargs) -> AgroScenarioEngine:
        return AgroScenarioEngine(config=AgroModelConfig(**kwargs))

    @pytest.mark.offline
    def test_model_config_defaults(self):
        cfg = AgroModelConfig()
        assert cfg.exchange_rates == [5.0, 5.5, 6.0]
        assert cfg.harvest_multipliers == [0.85, 1.0, 1.15]
        assert cfg.export_premium_pct == [0.0, 3.0, 6.0]
        assert cfg.base_price_brl == 130.0

    @pytest.mark.offline
    async def test_generates_27_scenarios_plus_baseline(self):
        engine = self._make_engine()
        hr = _make_hypothesis_result(1)

        result = await engine.simulate(hr)

        assert len(result.scenarios) == 28
        assert result.baseline is not None
        assert result.baseline.name == "baseline (status quo)"

    @pytest.mark.offline
    async def test_baseline_off_a_small_grid_keeps_a_valid_probability(self):
        engine = self._make_engine(
            exchange_rates=[5.0, 6.0], harvest_multipliers=[1.3, 1.6], export_premium_pct=[0.0]
        )
        result = await engine.simulate(_make_hypothesis_result(1))

        grid = [s for s in result.scenarios if s.scenario_id != result.baseline.scenario_id]
        assert result.baseline.probability == max(s.probability for s in grid)

    @pytest.mark.offline
    async def test_baseline_uses_median_values(self):
        engine = self._make_engine()
        hr = _make_hypothesis_result(1)

        result = await engine.simulate(hr)
        baseline = result.baseline

        assumptions = {a.variable: a.assumed_value for a in baseline.assumptions}
        assert assumptions["exchange_rate"] == pytest.approx(5.5)
        assert assumptions["harvest_multiplier"] == pytest.approx(1.0)
        assert assumptions["export_premium_pct"] == pytest.approx(3.0)

    @pytest.mark.offline
    def test_project_price_linear_combination(self):
        engine = self._make_engine(base_price_brl=100.0)
        price_base = engine._project_price(5.5, 1.0, 0.0)
        assert price_base == pytest.approx(100.0)

        price_high_fx = engine._project_price(6.0, 1.0, 0.0)
        expected = 100.0 * (1 + (6.0 - 5.5) / 5.5 * 0.5)
        assert price_high_fx == pytest.approx(expected)

        price_weak_harvest = engine._project_price(5.5, 0.85, 0.0)
        expected_wh = 100.0 * (1 + 0.06)
        assert price_weak_harvest == pytest.approx(expected_wh)

        price_premium = engine._project_price(5.5, 1.0, 6.0)
        expected_prem = 100.0 * (1 + 0.06)
        assert price_premium == pytest.approx(expected_prem)

    @pytest.mark.offline
    def test_projection_is_centered_on_the_configured_exchange_rates(self):
        engine = self._make_engine(base_price_brl=100.0, exchange_rates=[4.8, 5.2, 5.6])

        assert engine._project_price(5.2, 1.0, 0.0) == pytest.approx(100.0)

    @pytest.mark.offline
    def test_sensitivity_is_each_variable_share_of_the_price_range(self):
        engine = self._make_engine(base_price_brl=100.0)
        swings = {
            "exchange_rate": 0.5 * (6.0 - 5.0) / 5.5,
            "harvest_multiplier": 0.4 * (1.15 - 0.85),
            "export_premium_pct": 0.06,
        }
        total = sum(swings.values())

        sensitivity = engine._sensitivity()

        assert sensitivity == pytest.approx({k: v / total for k, v in swings.items()}, abs=1e-4)
        assert max(sensitivity, key=sensitivity.__getitem__) == "harvest_multiplier"

    @pytest.mark.offline
    def test_assess_risk_critical(self):
        engine = self._make_engine(base_price_brl=100.0)
        assert engine._assess_risk(151.0) == RiskLevel.CRITICAL
        assert engine._assess_risk(49.0) == RiskLevel.CRITICAL

    @pytest.mark.offline
    def test_assess_risk_high(self):
        engine = self._make_engine(base_price_brl=100.0)
        assert engine._assess_risk(135.0) == RiskLevel.HIGH
        assert engine._assess_risk(65.0) == RiskLevel.HIGH

    @pytest.mark.offline
    def test_assess_risk_medium(self):
        engine = self._make_engine(base_price_brl=100.0)
        assert engine._assess_risk(120.0) == RiskLevel.MEDIUM
        assert engine._assess_risk(80.0) == RiskLevel.MEDIUM

    @pytest.mark.offline
    def test_assess_risk_low(self):
        engine = self._make_engine(base_price_brl=100.0)
        assert engine._assess_risk(110.0) == RiskLevel.LOW
        assert engine._assess_risk(90.0) == RiskLevel.LOW

    @pytest.mark.offline
    def test_accepts_agro_config_as_fallback(self):
        """When constructed with AgroConfig, engine internally uses AgroModelConfig defaults."""
        engine = AgroScenarioEngine(config=AgroConfig())
        assert engine.config.base_price_brl == 130.0

    @pytest.mark.offline
    async def test_agro_probabilities_follow_past_move_frequency(self):
        prices = _series_from_changes(TEN, 2000.0)

        result = await self._make_engine().simulate(_price_history_result(prices[-1], prices))

        base = result.baseline.projected_outcome["price_brl"]
        grid = [s for s in result.scenarios if s.scenario_id != result.baseline.scenario_id]
        up = [s for s in grid if s.projected_outcome["price_brl"] > base * 1.05]
        down = [s for s in grid if s.projected_outcome["price_brl"] < base * 0.95]
        assert {s.probability_method for s in result.scenarios} == {"historical_frequency_centered"}
        assert sum(s.probability for s in grid) == pytest.approx(1.0, abs=1e-5)
        assert sum(s.probability for s in up) == pytest.approx((2 + 1 / 3) / 11, abs=1e-6)
        assert sum(s.probability for s in down) == pytest.approx((2 + 1 / 3) / 11, abs=1e-6)
        assert {s.name: s.probability for s in up if s.probability} == {
            "mid FX x weak harvest + premium 3%": pytest.approx((2 + 1 / 3) / 11, abs=1e-6)
        }
        assert {s.name: s.probability for s in down if s.probability} == {
            "mid FX x strong harvest + premium 3%": pytest.approx((2 + 1 / 3) / 11, abs=1e-6)
        }
        assert result.baseline.probability == pytest.approx((2 + 1 / 3) / 11, abs=1e-6)

    @pytest.mark.offline
    async def test_agro_probabilities_ignore_the_drift_of_the_window(self):
        prices = _series_from_changes([change + 0.035 for change in TEN], 2000.0)

        result = await self._make_engine().simulate(_price_history_result(prices[-1], prices))

        base = result.baseline.projected_outcome["price_brl"]
        grid = [s for s in result.scenarios if s.scenario_id != result.baseline.scenario_id]
        up = [s for s in grid if s.projected_outcome["price_brl"] > base * 1.05]
        down = [s for s in grid if s.projected_outcome["price_brl"] < base * 0.95]
        assert sum(s.probability for s in up) == pytest.approx((2 + 1 / 3) / 11, abs=1e-6)
        assert sum(s.probability for s in down) == pytest.approx((2 + 1 / 3) / 11, abs=1e-6)

    @pytest.mark.offline
    async def test_agro_probabilities_short_history_keep_grid_weights(self):
        prices = _series_from_changes(TEN, 2000.0)

        short = await self._make_engine().simulate(_price_history_result(prices[-1], prices[:9]))
        unseen = await self._make_engine().simulate(_price_history_result(prices[-1], []))
        enough = await self._make_engine().simulate(_price_history_result(prices[-1], prices[:10]))

        assert {s.probability_method for s in short.scenarios} == {"inverse_distance_to_baseline"}
        assert [s.probability for s in short.scenarios] == [s.probability for s in unseen.scenarios]
        assert {s.probability_method for s in enough.scenarios} == {"historical_frequency_centered"}

    @pytest.mark.offline
    async def test_agro_interval_scales_projection_by_empirical_quantiles(self):
        prices = _series_from_changes(TEN, 2000.0)

        result = await self._make_engine().simulate(_price_history_result(prices[-1], prices))

        for scenario in result.scenarios:
            price = scenario.projected_outcome["price_brl"]
            assert scenario.interval_method == "empirical_quantiles_centered"
            assert scenario.confidence_interval == pytest.approx(
                (price * 0.94, price * 1.06), abs=0.01
            )

    @pytest.mark.offline
    async def test_agro_interval_short_history_is_fixed_volatility(self):
        prices = _series_from_changes(TEN, 2000.0)

        result = await self._make_engine().simulate(_price_history_result(prices[-1], prices[:9]))

        for scenario in result.scenarios:
            price = scenario.projected_outcome["price_brl"]
            assert scenario.interval_method == "fixed_volatility"
            assert scenario.confidence_interval == pytest.approx(
                (price * 0.88, price * 1.12), abs=0.01
            )


class TestAgroActionEmitter:
    def _make_emitter(self, **kwargs) -> AgroActionEmitter:
        return AgroActionEmitter(config=AgroConfig(**kwargs))

    def _make_simulation(
        self,
        baseline_price: float,
        scenario_prices: list[tuple[str, float, float, RiskLevel]],
    ) -> SimulationResult:
        """Build a SimulationResult with a baseline and extra scenarios.

        scenario_prices: list of (name, price, probability, risk_level).
        """
        source_ids = [uuid4()]
        baseline = Scenario(
            name="baseline (status quo)",
            description="Baseline",
            assumptions=[
                Assumption(variable="exchange_rate", assumed_value=5.5, justification="Mid"),
            ],
            projected_outcome={"price_brl": baseline_price},
            confidence_interval=(baseline_price * 0.88, baseline_price * 1.12),
            probability=0.5,
            risk_level=RiskLevel.MEDIUM,
            sensitivity={"exchange_rate": 0.5},
            source_hypotheses=source_ids,
        )

        scenarios = [baseline]
        for name, price, prob, risk in scenario_prices:
            scenarios.append(
                Scenario(
                    name=name,
                    description=f"Scenario {name}",
                    assumptions=[
                        Assumption(
                            variable="exchange_rate",
                            assumed_value=5.5,
                            justification="Test",
                        ),
                    ],
                    projected_outcome={"price_brl": price},
                    confidence_interval=(price * 0.88, price * 1.12),
                    probability=prob,
                    risk_level=risk,
                    sensitivity={"exchange_rate": 0.5},
                    source_hypotheses=source_ids,
                )
            )

        return SimulationResult(scenarios=scenarios, baseline=baseline)

    @pytest.mark.offline
    async def test_filter_upside_selects_above_threshold(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_price=100.0,
            scenario_prices=[
                ("big-up", 110.0, 0.4, RiskLevel.LOW),
                ("small-up", 103.0, 0.4, RiskLevel.LOW),
            ],
        )

        upside = emitter._filter_upside(sim)
        assert len(upside) == 1
        assert upside[0].name == "big-up"

    @pytest.mark.offline
    async def test_filter_downside_selects_below_threshold(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_price=100.0,
            scenario_prices=[
                ("big-down", 88.0, 0.4, RiskLevel.HIGH),
                ("small-down", 97.0, 0.4, RiskLevel.HIGH),
                ("low-risk-down", 88.0, 0.4, RiskLevel.LOW),
            ],
        )

        downside = emitter._filter_downside(sim)
        assert [s.name for s in downside] == ["big-down", "low-risk-down"]

    @pytest.mark.offline
    async def test_build_hold_recommendation_when_no_signals(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_price=100.0,
            scenario_prices=[
                ("flat-a", 101.0, 0.4, RiskLevel.LOW),
                ("flat-b", 99.0, 0.4, RiskLevel.LOW),
            ],
        )

        result = await emitter.decide(sim)
        assert len(result.decisions) == 1
        dec = result.decisions[0]
        assert dec.decision_type == DecisionType.REPORT
        assert "No actionable signal" in dec.title

    @pytest.mark.offline
    async def test_opportunity_alert_texts_hold_volume_into_the_rise(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_price=100.0,
            scenario_prices=[("big-up", 110.0, 0.4, RiskLevel.LOW)],
        )

        (decision,) = (await emitter.decide(sim)).decisions

        assert decision.decision_type == DecisionType.RECOMMENDATION
        assert (
            "(+10.0% vs baseline). "
            "Consider holding volume to forward sell or fix soja at that level. "
        ) in decision.recommendation
        assert decision.cost_of_error.false_positive == (
            "Volume held back for a rise that does not come stays unpriced and exposed to a fall"
        )
        assert decision.cost_of_error.false_negative == (
            "Volume sold or fixed at the baseline gives up a 10.0% rise"
        )

    @pytest.mark.offline
    async def test_unlikely_scenarios_act_together_when_their_sum_is_likely(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_price=100.0,
            scenario_prices=[
                ("down-a", 88.0, 0.12, RiskLevel.HIGH),
                ("down-b", 90.0, 0.1, RiskLevel.HIGH),
                ("down-c", 92.0, 0.1, RiskLevel.MEDIUM),
                ("flat", 100.0, 0.68, RiskLevel.LOW),
            ],
        )

        result = await emitter.decide(sim)
        assert [d.decision_type for d in result.decisions] == [DecisionType.ALERT] * 3
        assert all(d.confidence == pytest.approx(0.32) for d in result.decisions)

    @pytest.mark.offline
    async def test_unlikely_move_does_not_act(self):
        emitter = self._make_emitter()
        sim = self._make_simulation(
            baseline_price=100.0,
            scenario_prices=[
                ("down", 88.0, 0.04, RiskLevel.HIGH),
                ("flat", 100.0, 0.96, RiskLevel.LOW),
            ],
        )

        result = await emitter.decide(sim)
        assert [d.decision_type for d in result.decisions] == [DecisionType.REPORT]
        assert result.decisions[0].confidence == pytest.approx(0.96)

    @pytest.mark.offline
    async def test_agro_action_heuristic_weights_issue_report(self):
        simulation = await AgroScenarioEngine(AgroModelConfig()).simulate(_make_hypothesis_result())

        result = await self._make_emitter().decide(simulation)

        (decision,) = result.decisions
        assert decision.decision_type == DecisionType.REPORT
        assert decision.title.startswith("Not enough history")
        assert decision.confidence == 0.5

    @pytest.mark.offline
    async def test_agro_hold_confidence_counts_downside_mass(self):
        prices = _series_from_changes(ONE_IN_TEN, 2000.0)
        engine = AgroScenarioEngine(AgroModelConfig())
        simulation = await engine.simulate(_price_history_result(prices[-1], prices))

        result = await self._make_emitter().decide(simulation)

        (decision,) = result.decisions
        assert decision.decision_type == DecisionType.REPORT
        assert decision.confidence == pytest.approx(1 - 2 * (1 + 1 / 3) / 11, abs=1e-4)

    @pytest.mark.offline
    async def test_agro_decisions_two_moves_in_ten_act_both_ways(self):
        prices = _series_from_changes(TEN, 2000.0)
        engine = AgroScenarioEngine(AgroModelConfig())
        simulation = await engine.simulate(_price_history_result(prices[-1], prices))

        result = await self._make_emitter().decide(simulation)

        kinds = Counter((d.decision_type, d.title.split(":")[0]) for d in result.decisions)
        assert kinds == {
            (DecisionType.RECOMMENDATION, "Commercialisation opportunity"): 6,
            (DecisionType.ALERT, "Downside risk"): 6,
        }
        assert [d.confidence for d in result.decisions] == pytest.approx(
            [(2 + 1 / 3) / 11] * 12, abs=1e-4
        )

    @pytest.mark.offline
    async def test_agro_min_probability_is_configurable(self):
        prices = _series_from_changes(ONE_IN_TEN, 2000.0)
        engine = AgroScenarioEngine(AgroModelConfig())
        simulation = await engine.simulate(_price_history_result(prices[-1], prices))
        emitter = self._make_emitter(opportunity_min_probability=0.1, downside_min_probability=0.2)

        result = await emitter.decide(simulation)

        kinds = Counter((d.decision_type, d.title.split(":")[0]) for d in result.decisions)
        assert kinds == {(DecisionType.RECOMMENDATION, "Commercialisation opportunity"): 6}
        assert [d.confidence for d in result.decisions] == pytest.approx(
            [(1 + 1 / 3) / 11] * 6, abs=1e-4
        )

    @pytest.mark.offline
    def test_margin_alert_threshold_constant(self):
        assert MARGIN_ALERT_THRESHOLD_PCT == 5.0


class TestAgroMonitor:
    def _make_monitor(self, **kwargs) -> AgroMonitor:
        return AgroMonitor(config=AgroConfig(**kwargs))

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
                    description="Test condition",
                    metric="spread_pct",
                    operator="lt",
                    threshold=-5.0,
                    window="7 days",
                ),
            ],
            drivers=[
                DecisionDriver(
                    name="exchange_rate",
                    weight=0.5,
                    description="exchange_rate = 5.5",
                ),
            ],
            confidence=0.6,
            risk_level=RiskLevel.HIGH,
            cost_of_error=CostOfError(
                false_positive="Unnecessary hedge",
                false_negative="Unhedged loss",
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
    async def test_agro_monitor_drift_reaches_scorecards(self, monkeypatch):
        degradation = SourceDegradation(
            source_id="cepea",
            previous_reliability=1.0,
            current_reliability=0.5,
            reason="Drift check failed: timeout",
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


class TestAgroCoherenceImprovements:
    """Tests for context, probability_method, aggregation_methods, priority, accuracy_trend."""

    @pytest.mark.offline
    async def test_analyzer_populates_context(self):
        analyzer = AgroAnalyzer(config=AgroConfig())
        compression = _make_compression([100.0, 102.0, 98.0, 101.0, 99.0])
        result = await analyzer.analyze(compression)

        assert "price" in result.context
        assert result.context["price"] == pytest.approx(99.0)

    @pytest.mark.offline
    async def test_agro_analyzer_history_carries_price_series(self):
        prices = [100.0, 102.0, 98.0, 101.0, 99.0]
        analyzer = AgroAnalyzer(config=AgroConfig())

        result = await analyzer.analyze(_make_compression(prices))

        assert result.history == {"price": prices}
        assert result.context["price"] == prices[-1]

    @pytest.mark.offline
    async def test_model_anchors_baseline_from_context(self):
        engine = AgroScenarioEngine(config=AgroModelConfig())
        hr = HypothesisResult(
            hypotheses=[_make_hypothesis()],
            states_analyzed=4,
            context={"price": 142.50},
        )

        await engine.simulate(hr)
        assert engine.config.base_price_brl == pytest.approx(142.50)

    @pytest.mark.offline
    async def test_model_uses_default_baseline_without_context(self):
        engine = AgroScenarioEngine(config=AgroModelConfig())
        hr = _make_hypothesis_result(1)

        await engine.simulate(hr)
        assert engine.config.base_price_brl == pytest.approx(130.0)

    @pytest.mark.offline
    async def test_scenarios_have_probability_method(self):
        engine = AgroScenarioEngine(config=AgroModelConfig())
        hr = _make_hypothesis_result(1)

        result = await engine.simulate(hr)

        assert {s.probability_method for s in result.scenarios} == {"inverse_distance_to_baseline"}

    @pytest.mark.offline
    async def test_scenario_probabilities_sum_to_one(self):
        engine = AgroScenarioEngine(config=AgroModelConfig())
        result = await engine.simulate(_make_hypothesis_result(1))

        grid = [s for s in result.scenarios if s.scenario_id != result.baseline.scenario_id]
        assert sum(s.probability for s in grid) == pytest.approx(1.0, abs=1e-3)
        assert max(s.probability for s in grid) <= result.baseline.probability

    @pytest.mark.offline
    async def test_decisions_have_priority_and_sorted(self):
        emitter = AgroActionEmitter(config=AgroConfig())
        source_ids = [uuid4()]
        baseline = Scenario(
            name="baseline (status quo)",
            description="Baseline",
            assumptions=[
                Assumption(
                    variable="exchange_rate",
                    assumed_value=5.5,
                    justification="Mid",
                ),
            ],
            projected_outcome={"price_brl": 130.0},
            confidence_interval=(114.4, 145.6),
            probability=0.5,
            risk_level=RiskLevel.MEDIUM,
            sensitivity={"exchange_rate": 0.5},
            source_hypotheses=source_ids,
        )
        high_risk = Scenario(
            name="big-up",
            description="Big up",
            assumptions=[
                Assumption(
                    variable="exchange_rate",
                    assumed_value=6.0,
                    justification="Test",
                ),
            ],
            projected_outcome={"price_brl": 160.0},
            confidence_interval=(140.8, 179.2),
            probability=0.5,
            risk_level=RiskLevel.HIGH,
            sensitivity={"exchange_rate": 0.5},
            source_hypotheses=source_ids,
        )
        low_risk = Scenario(
            name="small-up",
            description="Small up",
            assumptions=[
                Assumption(
                    variable="exchange_rate",
                    assumed_value=5.8,
                    justification="Test",
                ),
            ],
            projected_outcome={"price_brl": 140.0},
            confidence_interval=(123.2, 156.8),
            probability=0.5,
            risk_level=RiskLevel.MEDIUM,
            sensitivity={"exchange_rate": 0.5},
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
        monitor = AgroMonitor(config=AgroConfig())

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
                    window="7 days",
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
