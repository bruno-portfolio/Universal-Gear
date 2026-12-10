"""Unit tests for all built-in stage implementations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import numpy as np
import pytest

from universal_gear.core.contracts import (
    CompressionResult,
    DecisionResult,
    DecisionType,
    Granularity,
    MarketState,
    RiskLevel,
    SignalValue,
    SimulationResult,
)
from universal_gear.core.stats import (
    centered_changes,
    move_shares,
    walk_forward_deviations,
    walk_forward_p_value,
)
from universal_gear.stages.actions.alert import AlertConfig, ConditionalAlertEmitter
from universal_gear.stages.analyzers.seasonal import (
    MIN_CYCLES_FOR_BASELINE,
    SeasonalAnalyzerConfig,
    SeasonalAnomalyDetector,
)
from universal_gear.stages.analyzers.zscore import ZScoreAnalyzerConfig, ZScoreDetector
from universal_gear.stages.collectors.synthetic import (
    SyntheticCollector,
    SyntheticCollectorConfig,
)
from universal_gear.stages.models.conditional import (
    ConditionalModelConfig,
    ConditionalScenarioEngine,
)
from universal_gear.stages.models.montecarlo import (
    DistributionSpec,
    MonteCarloModelConfig,
    MonteCarloSimulator,
)
from universal_gear.stages.monitors.backtest import BacktestConfig, BacktestMonitor
from universal_gear.stages.processors.aggregator import AggregatorConfig, AggregatorProcessor


def _make_market_states(
    n: int,
    *,
    price_values: list[float] | None = None,
    domain: str = "test",
) -> list[MarketState]:
    """Build *n* weekly MarketStates with configurable price signals."""
    base = datetime(2024, 1, 1, tzinfo=UTC)
    if price_values is None:
        price_values = [100.0 + i for i in range(n)]
    states: list[MarketState] = []
    for i in range(n):
        states.append(
            MarketState(
                domain=domain,
                period_start=base + timedelta(weeks=i),
                period_end=base + timedelta(weeks=i + 1),
                granularity=Granularity.WEEKLY,
                signals=[SignalValue(name="price", value=price_values[i], unit="BRL")],
                lineage=[uuid4()],
                source_reliability=0.9,
            )
        )
    return states


def _compression_from_states(states: list[MarketState]) -> CompressionResult:
    return CompressionResult(
        states=states,
        records_consumed=len(states) * 7,
        records_produced=len(states),
    )


async def _run_pipeline_up_to_simulation() -> SimulationResult:
    """Run collector -> processor -> analyzer -> simulator inline."""
    collector = SyntheticCollector(
        SyntheticCollectorConfig(n_records=90, seed=42, anomaly_start=75, anomaly_magnitude=0.25)
    )
    collection = await collector.collect()

    processor = AggregatorProcessor(AggregatorConfig(domain="test"))
    compression = await processor.process(collection)

    analyzer = ZScoreDetector(ZScoreAnalyzerConfig())
    hypotheses = await analyzer.analyze(compression)

    engine = ConditionalScenarioEngine(ConditionalModelConfig())
    return await engine.simulate(hypotheses)


async def _run_pipeline_up_to_decision() -> DecisionResult:
    """Run the full pipeline up to the decision stage."""
    simulation = await _run_pipeline_up_to_simulation()
    emitter = ConditionalAlertEmitter(AlertConfig())
    return await emitter.decide(simulation)


class TestSyntheticCollector:
    """Tests for SyntheticCollector (stages.collectors.synthetic)."""

    @pytest.mark.offline
    async def test_collect_returns_correct_number_of_events(self):
        cfg = SyntheticCollectorConfig(
            n_records=90, seed=42, anomaly_start=75, anomaly_magnitude=0.25, failure_rate=0.1
        )
        collector = SyntheticCollector(cfg)
        result = await collector.collect()

        assert len(result.events) == 90

    @pytest.mark.offline
    async def test_collect_is_deterministic_with_seed(self):
        cfg = SyntheticCollectorConfig(
            n_records=90, seed=42, anomaly_start=75, anomaly_magnitude=0.25, failure_rate=0.1
        )
        result_a = await SyntheticCollector(cfg).collect()
        result_b = await SyntheticCollector(cfg).collect()

        prices_a = [e.data.get("price") for e in result_a.events]
        prices_b = [e.data.get("price") for e in result_b.events]
        assert prices_a == prices_b

    @pytest.mark.offline
    async def test_collect_injects_anomalies_after_start(self):
        cfg_no_anomaly = SyntheticCollectorConfig(
            n_records=90, seed=42, anomaly_start=None, anomaly_magnitude=0.0, failure_rate=0.0
        )
        cfg_anomaly = SyntheticCollectorConfig(
            n_records=90, seed=42, anomaly_start=75, anomaly_magnitude=0.25, failure_rate=0.0
        )
        result_clean = await SyntheticCollector(cfg_no_anomaly).collect()
        result_anomaly = await SyntheticCollector(cfg_anomaly).collect()

        for day in range(75, 90):
            clean_price = result_clean.events[day].data.get("price", 0)
            anomaly_price = result_anomaly.events[day].data.get("price", 0)
            assert anomaly_price > clean_price, (
                f"Day {day}: anomaly price {anomaly_price} should exceed clean price {clean_price}"
            )

    @pytest.mark.offline
    async def test_collect_injects_failures(self):
        cfg = SyntheticCollectorConfig(
            n_records=90, seed=42, anomaly_start=75, anomaly_magnitude=0.25, failure_rate=0.1
        )
        result = await SyntheticCollector(cfg).collect()

        report = result.quality_report
        assert report.valid_records < report.total_records
        assert len(report.flags) > 0

    @pytest.mark.offline
    async def test_collect_reliability_score_positive(self):
        cfg = SyntheticCollectorConfig(
            n_records=90, seed=42, anomaly_start=75, anomaly_magnitude=0.25, failure_rate=0.1
        )
        result = await SyntheticCollector(cfg).collect()

        assert result.quality_report.reliability_score > 0


class TestAggregatorProcessor:
    """Tests for AggregatorProcessor (stages.processors.aggregator)."""

    @pytest.mark.offline
    async def test_process_produces_market_states(self):
        collector = SyntheticCollector(
            SyntheticCollectorConfig(n_records=90, seed=42, failure_rate=0.0)
        )
        collection = await collector.collect()

        processor = AggregatorProcessor(AggregatorConfig(domain="test"))
        compression = await processor.process(collection)

        assert len(compression.states) > 0
        assert all(isinstance(s, MarketState) for s in compression.states)

    @pytest.mark.offline
    async def test_process_weekly_granularity_bucketing(self):
        collector = SyntheticCollector(
            SyntheticCollectorConfig(n_records=14, seed=7, failure_rate=0.0)
        )
        collection = await collector.collect()

        processor = AggregatorProcessor(
            AggregatorConfig(domain="test", granularity=Granularity.WEEKLY)
        )
        compression = await processor.process(collection)

        assert len(compression.states) == 2
        for state in compression.states:
            assert state.granularity == Granularity.WEEKLY

    @pytest.mark.offline
    async def test_process_signal_aggregation(self):
        collector = SyntheticCollector(
            SyntheticCollectorConfig(n_records=7, seed=99, failure_rate=0.0)
        )
        collection = await collector.collect()

        processor = AggregatorProcessor(AggregatorConfig(domain="test"))
        compression = await processor.process(collection)

        assert len(compression.states) >= 1
        state = compression.states[0]
        signal_names = {s.name for s in state.signals}
        assert "price" in signal_names
        assert "demand" in signal_names

    @pytest.mark.offline
    async def test_process_records_consumed_matches_events(self, collection_result):
        processor = AggregatorProcessor(AggregatorConfig(domain="test"))
        compression = await processor.process(collection_result)

        assert compression.records_consumed == len(collection_result.events)


class TestSeasonalAnomalyDetector:
    """Tests for SeasonalAnomalyDetector (stages.analyzers.seasonal)."""

    @pytest.mark.offline
    async def test_detects_anomaly_against_the_same_phase(self):
        prices = [100.0, 130.0, 101.0, 129.0, 99.0, 131.0, 100.5, 130.5, 160.0]
        states = _make_market_states(len(prices), price_values=prices)
        compression = _compression_from_states(states)

        analyzer = SeasonalAnomalyDetector(SeasonalAnalyzerConfig(cycle_periods=2))
        result = await analyzer.analyze(compression)

        assert len(result.hypotheses) == 1
        assert "above" in result.hypotheses[0].statement.lower()

    @pytest.mark.offline
    async def test_confidence_ranks_deviation_among_earlier_same_phase_deviations(self):
        prices = [9.0, 19.0, 29.0, 10.0, 20.0, 30.0, 11.0, 21.0, 31.0, 13.0, 20.5, 32.5]
        states = _make_market_states(len(prices), price_values=prices)

        result = await SeasonalAnomalyDetector(SeasonalAnalyzerConfig(cycle_periods=3)).analyze(
            _compression_from_states(states)
        )

        (hypothesis,) = result.hypotheses
        assert "2.5 std devs above" in hypothesis.statement
        assert hypothesis.confidence == 0.3333
        assert "walk-forward p-value 0.67 over 2 earlier scored periods" in hypothesis.rationale

    @pytest.mark.offline
    async def test_confidence_is_zero_with_exactly_three_cycles(self):
        prices = [100.0, 130.0, 101.0, 129.0, 99.0, 131.0, 160.0]
        states = _make_market_states(len(prices), price_values=prices)

        result = await SeasonalAnomalyDetector(SeasonalAnalyzerConfig(cycle_periods=2)).analyze(
            _compression_from_states(states)
        )

        (hypothesis,) = result.hypotheses
        assert "above" in hypothesis.statement
        assert hypothesis.confidence == 0.0
        assert "walk-forward p-value 1.00 over 0 earlier scored periods" in hypothesis.rationale

    @pytest.mark.offline
    async def test_value_normal_for_its_phase_is_a_normal_range_hypothesis(self):
        cycle = [100.0, 101.0, 99.0, 100.0, 102.0, 98.0, 100.0]
        prices = [p for peak in [298.0, 301.0, 302.0, 300.0] for p in [*cycle, peak]]
        states = _make_market_states(len(prices), price_values=prices)
        compression = _compression_from_states(states)

        analyzer = SeasonalAnomalyDetector(SeasonalAnalyzerConfig(cycle_periods=8))
        result = await analyzer.analyze(compression)

        (hypothesis,) = result.hypotheses
        assert "within its seasonal range (0.2 std devs" in hypothesis.statement
        assert hypothesis.confidence == 0.5
        assert "stays in range is not measured" in hypothesis.rationale

    @pytest.mark.offline
    async def test_seasonal_calm_series_emits_normal_range_hypothesis(self):
        prices = [9.0, 19.0, 11.0, 21.0, 10.0, 20.0, 10.0, 21.5, 12.0, 20.0, 11.0]
        states = _make_market_states(len(prices), price_values=prices)

        result = await SeasonalAnomalyDetector(SeasonalAnalyzerConfig(cycle_periods=2)).analyze(
            _compression_from_states(states)
        )

        (hypothesis,) = result.hypotheses
        assert "within its seasonal range (0.5 std devs" in hypothesis.statement
        assert hypothesis.confidence == 0.75
        assert "in 3 of 4 cases (75%)" in hypothesis.rationale
        (validation,) = hypothesis.validation_criteria
        assert (validation.operator, validation.threshold) == ("between", (-2.0, 2.0))
        assert [(c.operator, c.threshold) for c in hypothesis.falsification_criteria] == [
            ("gt", 2.0),
            ("lt", -2.0),
        ]

    @pytest.mark.offline
    async def test_seasonal_constant_phase_repeated_is_normal_range_without_measure(self):
        prices = [100.0, 50.0, 100.0, 60.0, 100.0, 70.0, 100.0]
        states = _make_market_states(len(prices), price_values=prices)

        result = await SeasonalAnomalyDetector(SeasonalAnalyzerConfig(cycle_periods=2)).analyze(
            _compression_from_states(states)
        )

        (hypothesis,) = result.hypotheses
        assert "within its seasonal range" in hypothesis.statement
        assert hypothesis.confidence == 0.5
        assert "no spread to measure" in hypothesis.rationale

    @pytest.mark.offline
    @pytest.mark.parametrize(("current", "direction"), [(110.0, "above"), (90.0, "below")])
    async def test_seasonal_constant_phase_broken_deviates_in_its_direction(
        self, current, direction
    ):
        prices = [100.0, 50.0, 100.0, 60.0, 100.0, 70.0, current]
        states = _make_market_states(len(prices), price_values=prices)

        result = await SeasonalAnomalyDetector(SeasonalAnalyzerConfig(cycle_periods=2)).analyze(
            _compression_from_states(states)
        )

        (hypothesis,) = result.hypotheses
        assert f"is {direction} its constant seasonal value" in hypothesis.statement
        assert hypothesis.confidence == 0.5
        assert "the deviation cannot be scaled" in hypothesis.rationale

    @pytest.mark.offline
    async def test_needs_minimum_cycles_for_baseline(self):
        prices = [*[100.0, 130.0] * (MIN_CYCLES_FOR_BASELINE - 1), 200.0]
        states = _make_market_states(len(prices), price_values=prices)
        compression = _compression_from_states(states)

        analyzer = SeasonalAnomalyDetector(SeasonalAnalyzerConfig(cycle_periods=2))
        result = await analyzer.analyze(compression)

        assert result.hypotheses == []

    @pytest.mark.offline
    async def test_states_analyzed_count(self, compression_result):
        analyzer = SeasonalAnomalyDetector(SeasonalAnalyzerConfig())
        result = await analyzer.analyze(compression_result)

        assert result.states_analyzed == len(compression_result.states)


class TestZScoreDetector:
    """Tests for ZScoreDetector and its walk-forward confidence (stages.analyzers.zscore)."""

    @pytest.mark.offline
    async def test_confidence_cannot_exceed_what_the_window_supports(self):
        prices = [100.0, 101.0, 500.0]
        states = _make_market_states(len(prices), price_values=prices)

        result = await ZScoreDetector(ZScoreAnalyzerConfig()).analyze(
            _compression_from_states(states)
        )

        assert len(result.hypotheses) == 1
        assert result.hypotheses[0].confidence == 0.0
        assert "walk-forward p-value=1.00" in result.hypotheses[0].rationale

    @pytest.mark.offline
    async def test_confidence_counts_earlier_windows_that_strayed_as_far(self):
        prices = [10.0, 11.0, 10.0, 20.0, 11.0, 10.0, 11.0, 14.0, 10.0, 11.0, 10.0, 13.0]
        states = _make_market_states(len(prices), price_values=prices)

        result = await ZScoreDetector(ZScoreAnalyzerConfig(window_size=4)).analyze(
            _compression_from_states(states)
        )

        (hypothesis,) = result.hypotheses
        assert "z-score 4.62" in hypothesis.statement
        assert hypothesis.confidence == pytest.approx(1 - 3 / 10)
        assert "walk-forward p-value=0.30" in hypothesis.rationale

    @pytest.mark.offline
    async def test_zscore_calm_series_emits_normal_range_hypothesis(self):
        prices = [10.0, 11.0, 10.0, 14.0, 10.0, 11.0, 10.5]
        states = _make_market_states(len(prices), price_values=prices)

        result = await ZScoreDetector(ZScoreAnalyzerConfig()).analyze(
            _compression_from_states(states)
        )

        (hypothesis,) = result.hypotheses
        assert "within normal range (z-score -0.32)" in hypothesis.statement
        assert hypothesis.confidence == 0.75
        assert "in 3 of 4 cases (75%)" in hypothesis.rationale
        (validation,) = hypothesis.validation_criteria
        assert (validation.operator, validation.threshold) == ("between", (-2.0, 2.0))
        assert [(c.operator, c.threshold) for c in hypothesis.falsification_criteria] == [
            ("gt", 2.0),
            ("lt", -2.0),
        ]

    @pytest.mark.offline
    async def test_zscore_calm_short_series_is_normal_range_without_measure(self):
        prices = [100.0, 101.0, 100.5]
        states = _make_market_states(len(prices), price_values=prices)

        result = await ZScoreDetector(ZScoreAnalyzerConfig()).analyze(
            _compression_from_states(states)
        )

        (hypothesis,) = result.hypotheses
        assert "within normal range" in hypothesis.statement
        assert hypothesis.confidence == 0.5
        assert "stays in range is not measured" in hypothesis.rationale

    @pytest.mark.offline
    async def test_zscore_constant_window_repeated_is_normal_range_without_measure(self):
        prices = [100.0, 100.0, 100.0, 100.0]
        states = _make_market_states(len(prices), price_values=prices)

        result = await ZScoreDetector(ZScoreAnalyzerConfig()).analyze(
            _compression_from_states(states)
        )

        (hypothesis,) = result.hypotheses
        assert "within normal range (unchanged at 100.00)" in hypothesis.statement
        assert hypothesis.confidence == 0.5
        assert "no spread to measure" in hypothesis.rationale

    @pytest.mark.offline
    @pytest.mark.parametrize(
        ("current", "direction", "operator", "threshold"),
        [(105.0, "above", "gt", 2.0), (95.0, "below", "lt", -2.0)],
    )
    async def test_zscore_constant_window_broken_is_outlier_in_its_direction(
        self, current, direction, operator, threshold
    ):
        prices = [100.0, 100.0, 100.0, current]
        states = _make_market_states(len(prices), price_values=prices)

        result = await ZScoreDetector(ZScoreAnalyzerConfig()).analyze(
            _compression_from_states(states)
        )

        (hypothesis,) = result.hypotheses
        assert f"Statistical outlier: 'price' {direction} a constant" in hypothesis.statement
        assert hypothesis.confidence == 0.5
        assert "cannot be scaled" in hypothesis.rationale
        (validation,) = hypothesis.validation_criteria
        assert (validation.operator, validation.threshold) == (operator, threshold)

    @pytest.mark.offline
    def test_walk_forward_p_value_steady_ramp(self):
        ramp = [float(v) for v in range(1, 14)]

        for window in (None, 10):
            *past, current = walk_forward_deviations(ramp, window)
            assert walk_forward_p_value(past, current) == 1.0

    @pytest.mark.offline
    def test_walk_forward_p_value_spike_after_flat_series(self):
        values = [10.0, 11.0, 10.0, 11.0, 10.0, 11.0, 20.0]

        *past, current = walk_forward_deviations(values)

        assert past == pytest.approx([-(0.5**0.5), 2 / 3**0.5, -(3**0.5) / 2, 1.2**0.5])
        assert current == pytest.approx(9.5 / 0.3**0.5)
        assert walk_forward_p_value(past, current) == pytest.approx(1 / 5)

    @pytest.mark.offline
    def test_walk_forward_p_value_short_history(self):
        values = [100.0, 101.0, 500.0]

        past = walk_forward_deviations(values[:-1])

        assert past == []
        assert walk_forward_p_value(past, walk_forward_deviations(values)[-1]) == 1.0

    @pytest.mark.offline
    @pytest.mark.parametrize("window_size", [-3, 0, 1, 2])
    def test_config_rejects_window_too_short_for_a_deviation(self, window_size):
        with pytest.raises(ValueError, match="greater than or equal to 3"):
            ZScoreAnalyzerConfig(window_size=window_size)

    @pytest.mark.offline
    def test_conformal_p_value_is_exact_for_exchangeable_values(self):
        from universal_gear.core.stats import conformal_p_value

        rng = np.random.default_rng(7)
        p_values = np.array(
            [conformal_p_value(w[:-1].tolist(), float(w[-1])) for w in rng.normal(size=(4000, 10))]
        )

        assert np.mean(p_values <= 0.1) == pytest.approx(0.1, abs=0.015)
        assert p_values.min() == pytest.approx(0.1)


class TestMoveStatistics:
    """Tests for the centered changes and their shares among projected moves (core.stats)."""

    @pytest.mark.offline
    def test_centered_changes_horizon_two(self):
        changes = centered_changes([100, 100, 110, 99, 121], 2)

        assert changes == pytest.approx([0.0366667, -0.0733333, 0.0366667], abs=1e-6)

    @pytest.mark.offline
    def test_centered_changes_short_or_non_positive_series_is_empty(self):
        assert centered_changes([1, 2], 2) == []
        assert centered_changes([1, 0, 2, 3], 2) == []

    @pytest.mark.offline
    def test_move_shares_each_side_gets_its_frequency(self):
        changes = [-0.08, -0.01, 0.0, 0.02, 0.06, 0.07, 0.12, 0.03]
        moves = [-0.125, -0.075, 0.0, 0.075, 0.125]

        shares = move_shares(changes, moves, 0.05)

        assert shares == pytest.approx(
            [0, (1 + 1 / 3) / 9, (4 + 1 / 3) / 9, (2 + 1 / 3) / 9, 1 / 9]
        )

    @pytest.mark.offline
    def test_move_shares_change_stays_on_its_side_of_the_margin(self):
        assert move_shares([0.051], [0.04, 0.10], 0.05) == pytest.approx(
            [(2 / 3) / 2, (1 + 1 / 3) / 2]
        )
        assert move_shares([0.051], [0.04, 0.10]) == [1.0, 0.0]

    @pytest.mark.offline
    def test_move_shares_ties_split_equally(self):
        assert move_shares([0.0], [-0.02, 0.02, 0.02]) == pytest.approx([1 / 3] * 3)

    @pytest.mark.offline
    def test_move_shares_side_without_move_goes_to_nearest(self):
        assert move_shares([-0.08], [0.0, 0.075], 0.05) == pytest.approx(
            [(1 + 2 / 3) / 2, (1 / 3) / 2]
        )

    @pytest.mark.offline
    def test_move_shares_pseudo_observation_never_zero(self):
        shares = move_shares([0.0], [-0.075, 0.0, 0.075], 0.05)

        assert all(share > 0 for share in shares)
        assert shares == pytest.approx([(1 / 3) / 2, (1 + 1 / 3) / 2, (1 / 3) / 2])

    @pytest.mark.offline
    def test_move_shares_empty_input_raises(self):
        with pytest.raises(ValueError, match="at least one change and one move"):
            move_shares([], [0.0])
        with pytest.raises(ValueError, match="at least one change and one move"):
            move_shares([0.0], [])


class TestConditionalScenarioEngine:
    """Tests for ConditionalScenarioEngine (stages.models.conditional)."""

    @pytest.mark.offline
    async def test_generates_cartesian_product_plus_baseline(self, hypothesis_result):
        cfg = ConditionalModelConfig()
        engine = ConditionalScenarioEngine(cfg)
        result = await engine.simulate(hypothesis_result)

        expected_cartesian = 3 * 3
        assert len(result.scenarios) == expected_cartesian + 1

    @pytest.mark.offline
    async def test_probabilities_of_the_product_sum_to_one(self, hypothesis_result):
        engine = ConditionalScenarioEngine(ConditionalModelConfig())
        result = await engine.simulate(hypothesis_result)

        assert result.baseline is not None
        product = [s for s in result.scenarios if s is not result.baseline]
        assert sum(s.probability for s in product) == pytest.approx(1.0, abs=1e-3)
        assert result.baseline.probability == max(s.probability for s in product)

    @pytest.mark.offline
    async def test_baseline_off_the_grid_takes_its_nearest_point(self, hypothesis_result):
        config = ConditionalModelConfig(
            variables={"exchange_rate": [4.8, 5.2, 5.6, 6.0], "demand_index": [0.8, 1.0, 1.2]}
        )
        result = await ConditionalScenarioEngine(config).simulate(hypothesis_result)

        assert result.baseline is not None
        product = [s for s in result.scenarios if s is not result.baseline]
        assert result.baseline.probability == max(s.probability for s in product)

    @pytest.mark.offline
    async def test_projection_moves_with_the_change_against_the_median(self, hypothesis_result):
        engine = ConditionalScenarioEngine(ConditionalModelConfig())
        result = await engine.simulate(hypothesis_result)

        assert result.baseline is not None
        assert result.baseline.projected_outcome["price"] == 100.0
        prices = {s.name: s.projected_outcome["price"] for s in result.scenarios}
        assert prices["demand_index=1.0 x exchange_rate=5.6"] == pytest.approx(
            100.0 * (1 + 0.6 * (5.6 / 5.2 - 1)), abs=0.01
        )

    @pytest.mark.offline
    @pytest.mark.parametrize("values", [[], [-1.0, 0.0, 1.0], [-3.0, -2.0, -1.0]])
    def test_config_rejects_a_variable_without_a_positive_median(self, values):
        with pytest.raises(ValueError, match="positive median"):
            ConditionalModelConfig(variables={"spread": values})

    @pytest.mark.offline
    async def test_at_least_two_scenarios(self, hypothesis_result):
        engine = ConditionalScenarioEngine(ConditionalModelConfig())
        result = await engine.simulate(hypothesis_result)

        assert len(result.scenarios) >= 2

    @pytest.mark.offline
    async def test_baseline_is_in_scenarios_list(self, hypothesis_result):
        engine = ConditionalScenarioEngine(ConditionalModelConfig())
        result = await engine.simulate(hypothesis_result)

        assert result.baseline is not None
        baseline_ids = {s.scenario_id for s in result.scenarios}
        assert result.baseline.scenario_id in baseline_ids


def _monte_carlo(**kwargs) -> MonteCarloSimulator:
    return MonteCarloSimulator(
        MonteCarloModelConfig(
            distributions={"fx": DistributionSpec(mean=1.0, std=0.1)},
            sensitivity_weights={"fx": 1.0},
            **kwargs,
        )
    )


class TestMonteCarloSimulator:
    """Tests for MonteCarloSimulator (stages.models.montecarlo)."""

    @pytest.mark.offline
    async def test_scenarios_are_bands_whose_probabilities_sum_to_one(self, hypothesis_result):
        result = await _monte_carlo().simulate(hypothesis_result)

        assert [s.probability for s in result.scenarios] == [0.05, 0.9, 0.05]
        assert all(s.probability_method == "monte_carlo_band_mass" for s in result.scenarios)

    @pytest.mark.offline
    async def test_default_distribution_is_a_neutral_multiplier(self, hypothesis_result):
        simulator = MonteCarloSimulator(
            MonteCarloModelConfig(
                distributions={"fx": DistributionSpec()},
                sensitivity_weights={"fx": 1.0},
            )
        )
        result = await simulator.simulate(hypothesis_result)

        assert result.baseline is not None
        assert result.baseline.projected_outcome["price"] == pytest.approx(100.0, abs=1.0)
        assert all(s.confidence_interval[0] > 0 for s in result.scenarios)

    @pytest.mark.offline
    async def test_projection_lies_inside_its_contiguous_band(self, hypothesis_result):
        result = await _monte_carlo().simulate(hypothesis_result)

        pessimistic, baseline, optimistic = result.scenarios
        for scenario in result.scenarios:
            low, high = scenario.confidence_interval
            assert low <= scenario.projected_outcome["price"] <= high
        assert pessimistic.confidence_interval[1] == baseline.confidence_interval[0]
        assert baseline.confidence_interval[1] == optimistic.confidence_interval[0]

    @pytest.mark.offline
    async def test_alert_does_not_act_on_a_five_percent_tail(self, hypothesis_result):
        simulation = await _monte_carlo().simulate(hypothesis_result)
        result = await ConditionalAlertEmitter(AlertConfig()).decide(simulation)

        assert [d.decision_type for d in result.decisions] == [DecisionType.REPORT]

    @pytest.mark.offline
    async def test_no_action_confidence_is_the_probability_of_no_risky_move(
        self, hypothesis_result
    ):
        simulator = MonteCarloSimulator(
            MonteCarloModelConfig(
                distributions={"fx": DistributionSpec(mean=1.0, std=0.2)},
                sensitivity_weights={"fx": 1.0},
                percentiles=(0.2, 0.8),
            )
        )
        simulation = await simulator.simulate(hypothesis_result)
        result = await ConditionalAlertEmitter(AlertConfig()).decide(simulation)

        assert [d.decision_type for d in result.decisions] == [DecisionType.REPORT]
        assert result.decisions[0].confidence == pytest.approx(0.6)


class TestConditionalAlertEmitter:
    """Tests for ConditionalAlertEmitter (stages.actions.alert)."""

    @pytest.mark.offline
    async def test_produces_at_least_one_decision(self, simulation_result):
        emitter = ConditionalAlertEmitter(AlertConfig())
        result = await emitter.decide(simulation_result)

        assert len(result.decisions) >= 1

    @pytest.mark.offline
    async def test_no_action_decision_when_nothing_qualifies(self):
        cfg = AlertConfig(min_probability=1.0, min_risk_level=RiskLevel.CRITICAL)

        from universal_gear.core.contracts import Assumption, Scenario

        base_scenario = Scenario(
            name="baseline (status quo)",
            description="Baseline",
            assumptions=[Assumption(variable="x", assumed_value=1.0, justification="test")],
            projected_outcome={"price": 100.0},
            confidence_interval=(90.0, 110.0),
            probability=0.5,
            risk_level=RiskLevel.LOW,
            source_hypotheses=[uuid4()],
        )
        other_scenario = Scenario(
            name="mild",
            description="Mild scenario",
            assumptions=[Assumption(variable="x", assumed_value=1.1, justification="test")],
            projected_outcome={"price": 101.0},
            confidence_interval=(91.0, 111.0),
            probability=0.2,
            risk_level=RiskLevel.LOW,
            source_hypotheses=[uuid4()],
        )
        sim = SimulationResult(scenarios=[base_scenario, other_scenario], baseline=base_scenario)

        emitter = ConditionalAlertEmitter(cfg)
        result = await emitter.decide(sim)

        assert len(result.decisions) == 1
        assert result.decisions[0].decision_type == DecisionType.REPORT
        assert "no actionable" in result.decisions[0].title.lower()

    @pytest.mark.offline
    async def test_scenarios_moving_the_same_way_act_on_their_summed_probability(self):
        from universal_gear.core.contracts import Assumption, Scenario

        def scenario(name: str, price: float, probability: float, risk: RiskLevel) -> Scenario:
            return Scenario(
                name=name,
                description=name,
                assumptions=[Assumption(variable="x", assumed_value=1.0, justification="test")],
                projected_outcome={"price": price},
                confidence_interval=(price * 0.9, price * 1.1),
                probability=probability,
                risk_level=risk,
                source_hypotheses=[uuid4()],
            )

        base = scenario("baseline (status quo)", 100.0, 0.4, RiskLevel.LOW)
        sim = SimulationResult(
            scenarios=[
                base,
                scenario("drop a", 80.0, 0.2, RiskLevel.HIGH),
                scenario("drop b", 85.0, 0.15, RiskLevel.MEDIUM),
                scenario("rise", 120.0, 0.25, RiskLevel.MEDIUM),
            ],
            baseline=base,
        )

        result = await ConditionalAlertEmitter(AlertConfig()).decide(sim)
        assert [d.title for d in result.decisions] == [
            "Downside alert: drop a",
            "Downside alert: drop b",
        ]
        assert [d.confidence for d in result.decisions] == pytest.approx([0.2, 0.35])

    @pytest.mark.offline
    async def test_risky_scenarios_act_without_a_baseline(self):
        from universal_gear.core.contracts import Assumption, Scenario

        def scenario(name: str, price: float, probability: float, risk: RiskLevel) -> Scenario:
            return Scenario(
                name=name,
                description=name,
                assumptions=[Assumption(variable="x", assumed_value=1.0, justification="test")],
                projected_outcome={"price": price},
                confidence_interval=(price * 0.9, price * 1.1),
                probability=probability,
                risk_level=risk,
                source_hypotheses=[uuid4()],
            )

        sim = SimulationResult(
            scenarios=[
                scenario("crash", 60.0, 0.4, RiskLevel.CRITICAL),
                scenario("boom", 150.0, 0.3, RiskLevel.CRITICAL),
                scenario("calm", 100.0, 0.3, RiskLevel.LOW),
            ]
        )

        result = await ConditionalAlertEmitter(AlertConfig()).decide(sim)

        assert [d.title for d in result.decisions] == ["Risk alert: crash", "Risk alert: boom"]
        assert [d.confidence for d in result.decisions] == pytest.approx([0.7, 0.7])
        assert all(d.conditions == [] for d in result.decisions)

    @pytest.mark.offline
    async def test_decision_from_full_pipeline(self):
        result = await _run_pipeline_up_to_decision()

        assert len(result.decisions) >= 1


class TestBacktestMonitor:
    """Tests for BacktestMonitor (stages.monitors.backtest)."""

    @pytest.mark.offline
    async def test_produces_one_scorecard_per_decision(self, decision_result):
        monitor = BacktestMonitor(BacktestConfig())
        feedback = await monitor.evaluate(decision_result)

        assert len(feedback.scorecards) == len(decision_result.decisions)

    @pytest.mark.offline
    async def test_decisions_without_observed_values_stay_pending(self, decision_result):
        feedback = await BacktestMonitor(BacktestConfig()).evaluate(decision_result)

        assert {sc.decision_outcome for sc in feedback.scorecards} == {"pending"}
        assert all(not sc.predictions_vs_reality for sc in feedback.scorecards)

    @pytest.mark.offline
    async def test_condition_is_checked_against_the_observed_value(self, decision_result):
        met = await BacktestMonitor(BacktestConfig(actuals={"spread_pct": -18.0})).evaluate(
            decision_result
        )
        missed = await BacktestMonitor(BacktestConfig(actuals={"spread_pct": -3.0})).evaluate(
            decision_result
        )

        assert [p.within_confidence for p in met.scorecards[0].predictions_vs_reality] == [True]
        assert met.scorecards[0].decision_outcome == "beneficial"
        assert [p.within_confidence for p in missed.scorecards[0].predictions_vs_reality] == [False]
        assert missed.scorecards[0].decision_outcome == "detrimental"

    @pytest.mark.offline
    async def test_scorecard_decision_id_matches(self, decision_result):
        monitor = BacktestMonitor(BacktestConfig())
        feedback = await monitor.evaluate(decision_result)

        expected_ids = {d.decision_id for d in decision_result.decisions}
        actual_ids = {sc.decision_id for sc in feedback.scorecards}
        assert actual_ids == expected_ids

    @pytest.mark.offline
    async def test_error_is_signed_predicted_minus_actual(self, decision_result):
        feedback = await BacktestMonitor(BacktestConfig(actuals={"spread_pct": -12.0})).evaluate(
            decision_result
        )

        (prediction,) = feedback.scorecards[0].predictions_vs_reality
        assert prediction.predicted == -15.0
        assert prediction.actual == -12.0
        assert prediction.error_pct == pytest.approx((-15.0 + 12.0) / 15.0 * 100)


class TestScorecardSummary:
    """Tests for the scorecard metrics (stages.monitors.scorecard)."""

    @pytest.mark.offline
    def test_errors_in_both_directions_cancel_in_bias_but_not_in_mae(self):
        from universal_gear.core.contracts import FeedbackResult, PredictionVsReality, Scorecard
        from universal_gear.stages.monitors.scorecard import summary

        def pvr(actual: float) -> PredictionVsReality:
            return PredictionVsReality(
                metric="price",
                predicted=100.0,
                actual=actual,
                error_pct=100.0 - actual,
                within_confidence=True,
            )

        scorecard = Scorecard(
            decision_id=uuid4(),
            predictions_vs_reality=[pvr(90.0), pvr(110.0)],
            decision_outcome="neutral",
        )
        metrics = summary(
            FeedbackResult(scorecards=[scorecard], sources_updated=0, thresholds_adjusted=0)
        )
        assert metrics["mae"] == 10.0
        assert metrics["bias"] == 0.0

    @pytest.mark.offline
    def test_pending_scorecards_are_counted_but_not_scored(self):
        from universal_gear.core.contracts import FeedbackResult, Scorecard
        from universal_gear.stages.monitors.scorecard import summary

        pending = Scorecard(
            decision_id=uuid4(), predictions_vs_reality=[], decision_outcome="pending"
        )
        metrics = summary(
            FeedbackResult(scorecards=[pending], sources_updated=0, thresholds_adjusted=0)
        )

        assert metrics["evaluated"] == 0
        assert metrics["pending"] == 1
