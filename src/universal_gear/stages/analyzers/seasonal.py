"""Seasonal anomaly detector — compares current values with the same phase of past cycles."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import numpy as np
from pydantic import BaseModel, Field

from universal_gear.core.contracts import (
    CompressionResult,
    Hypothesis,
    HypothesisResult,
    HypothesisStatus,
    MarketState,
    ValidationCriterion,
)
from universal_gear.core.interfaces import BaseAnalyzer
from universal_gear.core.registry import register_analyzer
from universal_gear.core.stats import same_phase_deviations, walk_forward_p_value

if TYPE_CHECKING:
    from uuid import UUID

DEFAULT_CYCLE_PERIODS = 12
DEFAULT_DEVIATION_THRESHOLD = 2.0
HYPOTHESIS_VALIDITY_DAYS = 30
MIN_CYCLES_FOR_BASELINE = 3
UNMEASURED_CONFIDENCE = 0.5


class SeasonalAnalyzerConfig(BaseModel):
    """Configuration for seasonal anomaly detection."""

    cycle_periods: int = Field(default=DEFAULT_CYCLE_PERIODS, ge=1)
    deviation_threshold: float = DEFAULT_DEVIATION_THRESHOLD
    signals_to_watch: list[str] = Field(default_factory=lambda: ["price"])
    validity_days: int = HYPOTHESIS_VALIDITY_DAYS


@register_analyzer("seasonal")
class SeasonalAnomalyDetector(BaseAnalyzer[SeasonalAnalyzerConfig]):
    """Detects deviations from historical seasonal patterns.

    The baseline is the values one, two, three... cycles (``cycle_periods``) before the current
    one, so a value normal for its time of year is not flagged; at least
    ``MIN_CYCLES_FOR_BASELINE`` past cycles are needed, otherwise no hypothesis is produced.

    Confidence is one minus the walk-forward p-value: the share of the periods, the latest
    included, whose deviation from the same phase of the cycles before them was at least as large.
    Every period with ``MIN_CYCLES_FOR_BASELINE`` earlier cycles is scored, all phases pooled, so
    ``m`` earlier scored periods cap the confidence at ``m / (m + 1)``, and with exactly
    ``MIN_CYCLES_FOR_BASELINE`` past cycles there is none and the confidence is 0.

    A value within the threshold gives a normal-range hypothesis instead, whose confidence is the
    share of the earlier scored periods that stayed within it, or 0.5 with none. Same-phase values
    with no spread give 0.5 too: normal range if the current value repeats them, a deviation in
    the direction it moved otherwise.
    """

    async def analyze(self, compression: CompressionResult) -> HypothesisResult:
        hypotheses: list[Hypothesis] = []

        for signal_name in self.config.signals_to_watch:
            signal_hypotheses = self._analyze_signal(compression.states, signal_name)
            hypotheses.extend(signal_hypotheses)

        return HypothesisResult(
            hypotheses=hypotheses,
            states_analyzed=len(compression.states),
        )

    def _analyze_signal(self, states: list[MarketState], signal_name: str) -> list[Hypothesis]:
        values = self._extract_signal(states, signal_name)
        cycle = self.config.cycle_periods
        same_phase = np.array(values[-1 - cycle :: -cycle])
        if len(same_phase) < MIN_CYCLES_FOR_BASELINE:
            return []

        mean = float(np.mean(same_phase))
        std = float(np.std(same_phase, ddof=1))
        current = values[-1]
        threshold = self.config.deviation_threshold
        source_ids = [s.state_id for s in states]
        baseline = (
            f"Current value {current:.2f} vs seasonal mean {mean:.2f} "
            f"(std {std:.2f}) of the same phase in the last {len(same_phase)} cycles "
            f"of {cycle} periods."
        )

        if std == 0:
            flat = (
                f"{baseline} The same-phase values are all equal, so there is no spread to measure"
            )
            if current == mean:
                return [
                    self._normal_range(
                        signal_name,
                        f"Signal '{signal_name}' within its seasonal range (repeats {mean:.2f})",
                        f"{flat}.",
                        UNMEASURED_CONFIDENCE,
                        source_ids,
                    )
                ]
            direction = "above" if current > mean else "below"
            return [
                self._seasonal_deviation(
                    signal_name,
                    f"Signal '{signal_name}' is {direction} its constant seasonal value",
                    f"{flat}, and the deviation cannot be scaled.",
                    UNMEASURED_CONFIDENCE,
                    source_ids,
                )
            ]

        deviation = abs(current - mean) / std
        past = same_phase_deviations(values[:-1], cycle, MIN_CYCLES_FOR_BASELINE)

        if deviation < threshold:
            within = sum(abs(d) < threshold for d in past)
            coverage = (
                f"Earlier periods stayed within {threshold} std devs of the same phase of the "
                f"cycles before them in {within} of {len(past)} cases ({within / len(past):.0%})."
                if past
                else "No earlier period could be scored against the same phase of the cycles "
                "before it, so how often the signal stays in range is not measured."
            )
            return [
                self._normal_range(
                    signal_name,
                    f"Signal '{signal_name}' within its seasonal range "
                    f"({deviation:.1f} std devs from seasonal mean)",
                    f"{baseline} Deviation of {deviation:.1f} standard deviations is within "
                    f"threshold {threshold}. {coverage}",
                    within / len(past) if past else UNMEASURED_CONFIDENCE,
                    source_ids,
                )
            ]

        p_value = walk_forward_p_value(past, deviation)
        direction = "above" if current > mean else "below"
        return [
            self._seasonal_deviation(
                signal_name,
                f"Signal '{signal_name}' is {deviation:.1f} std devs {direction} seasonal mean",
                f"{baseline} Deviation of {deviation:.1f} standard deviations "
                f"exceeds threshold {threshold}; "
                f"walk-forward p-value {p_value:.2f} over {len(past)} earlier scored periods.",
                1.0 - p_value,
                source_ids,
            )
        ]

    def _seasonal_deviation(
        self,
        signal_name: str,
        statement: str,
        rationale: str,
        confidence: float,
        source_ids: list[UUID],
    ) -> Hypothesis:
        return Hypothesis(
            statement=statement,
            rationale=rationale,
            status=HypothesisStatus.PENDING,
            confidence=round(confidence, 4),
            valid_until=datetime.now(UTC) + timedelta(days=self.config.validity_days),
            validation_criteria=[
                ValidationCriterion(
                    metric=f"{signal_name}_deviation_pct",
                    operator="gt",
                    threshold=self.config.deviation_threshold,
                    description=(
                        f"Deviation persists above {self.config.deviation_threshold} std devs"
                    ),
                ),
            ],
            falsification_criteria=[
                ValidationCriterion(
                    metric=f"{signal_name}_deviation_pct",
                    operator="lt",
                    threshold=1.0,
                    description=f"Signal '{signal_name}' returns within 1 std dev of mean",
                ),
            ],
            competing_hypotheses=["data_collection_error", "one_off_event"],
            source_states=source_ids,
        )

    def _normal_range(
        self,
        signal_name: str,
        statement: str,
        rationale: str,
        confidence: float,
        source_ids: list[UUID],
    ) -> Hypothesis:
        threshold = self.config.deviation_threshold
        return Hypothesis(
            statement=statement,
            rationale=rationale,
            status=HypothesisStatus.PENDING,
            confidence=round(confidence, 4),
            valid_until=datetime.now(UTC) + timedelta(days=self.config.validity_days),
            validation_criteria=[
                ValidationCriterion(
                    metric=f"{signal_name}_deviation_pct",
                    operator="between",
                    threshold=(-threshold, threshold),
                    description=f"Signal '{signal_name}' stays within its seasonal range",
                ),
            ],
            falsification_criteria=[
                ValidationCriterion(
                    metric=f"{signal_name}_deviation_pct",
                    operator="gt",
                    threshold=threshold,
                    description=f"Signal '{signal_name}' breaks above its seasonal range",
                ),
                ValidationCriterion(
                    metric=f"{signal_name}_deviation_pct",
                    operator="lt",
                    threshold=-threshold,
                    description=f"Signal '{signal_name}' breaks below its seasonal range",
                ),
            ],
            competing_hypotheses=["delayed_reaction", "new_equilibrium"],
            source_states=source_ids,
        )

    def _extract_signal(self, states: list[MarketState], signal_name: str) -> list[float]:
        values: list[float] = []
        for state in states:
            for signal in state.signals:
                if signal.name == signal_name:
                    values.append(signal.value)
                    break
        return values
