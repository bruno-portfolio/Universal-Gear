"""Z-score rolling-window anomaly detector."""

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
from universal_gear.core.stats import walk_forward_deviations, walk_forward_p_value

if TYPE_CHECKING:
    from uuid import UUID

DEFAULT_WINDOW_SIZE = 10
DEFAULT_ZSCORE_THRESHOLD = 2.0
HYPOTHESIS_VALIDITY_DAYS = 14
MIN_WINDOW_FILL = 3
UNMEASURED_CONFIDENCE = 0.5


class ZScoreAnalyzerConfig(BaseModel):
    """Configuration for rolling z-score detection."""

    window_size: int = Field(default=DEFAULT_WINDOW_SIZE, ge=MIN_WINDOW_FILL)
    threshold: float = DEFAULT_ZSCORE_THRESHOLD
    signals_to_watch: list[str] = Field(default_factory=lambda: ["price"])
    validity_days: int = HYPOTHESIS_VALIDITY_DAYS


@register_analyzer("zscore")
class ZScoreDetector(BaseAnalyzer[ZScoreAnalyzerConfig]):
    """Flags statistical outliers using a rolling z-score window.

    Each run tests only the latest value. Confidence is one minus its walk-forward p-value: the
    share of the periods, the latest included, whose z-score against their own rolling window was
    at least as large, so a series that often strays this far gets little confidence and ``m``
    earlier scored periods cap it at ``m / (m + 1)``. At the default window and threshold about
    one run in ten flags a value of a stable series, and repeated runs add up these false alarms:
    a hypothesis is a candidate for the monitor to check, not an event.

    A latest value within the threshold gives a normal-range hypothesis instead, whose confidence
    is the share of the earlier scored periods that stayed within it, or 0.5 with none. A window
    with no spread gives 0.5 too: normal range if the latest value repeats it, an outlier in the
    direction it moved otherwise. A signal with fewer than ``MIN_WINDOW_FILL`` values gives none.
    """

    async def analyze(self, compression: CompressionResult) -> HypothesisResult:
        hypotheses: list[Hypothesis] = []

        for signal_name in self.config.signals_to_watch:
            signal_hyps = self._analyze_signal(compression.states, signal_name)
            hypotheses.extend(signal_hyps)

        return HypothesisResult(
            hypotheses=hypotheses,
            states_analyzed=len(compression.states),
        )

    def _analyze_signal(self, states: list[MarketState], signal_name: str) -> list[Hypothesis]:
        values = self._extract_signal(states, signal_name)
        window = values[-self.config.window_size :]
        if len(window) < MIN_WINDOW_FILL:
            return []

        arr = np.array(window)
        mean = float(np.mean(arr[:-1]))
        std = float(np.std(arr[:-1], ddof=1))
        current = float(arr[-1])
        threshold = self.config.threshold
        source_ids = [s.state_id for s in states[-self.config.window_size :]]

        if std == 0:
            flat = (
                f"Rolling window of {len(window)} periods: the {len(window) - 1} before the "
                f"current one are all {mean:.2f}, so there is no spread to measure"
            )
            if current == mean:
                return [
                    self._normal_range(
                        signal_name,
                        f"'{signal_name}' within normal range (unchanged at {current:.2f})",
                        f"{flat}; current={current:.2f} repeats that value.",
                        UNMEASURED_CONFIDENCE,
                        source_ids,
                    )
                ]
            direction = "above" if current > mean else "below"
            return [
                self._outlier(
                    signal_name,
                    direction,
                    f"Statistical outlier: '{signal_name}' {direction} a constant rolling window",
                    f"{flat}; current={current:.2f} departs from that value by a deviation "
                    f"that cannot be scaled.",
                    UNMEASURED_CONFIDENCE,
                    source_ids,
                )
            ]

        zscore = (current - mean) / std
        past = walk_forward_deviations(values[:-1], self.config.window_size)
        summary = (
            f"Rolling window of {len(window)} periods: "
            f"mean={mean:.2f}, std={std:.2f}, current={current:.2f}, z-score={zscore:.2f}"
        )

        if abs(zscore) < threshold:
            within = sum(abs(d) < threshold for d in past)
            coverage = (
                f"Earlier periods stayed within {threshold} std devs of their rolling mean "
                f"in {within} of {len(past)} cases ({within / len(past):.0%})."
                if past
                else "No earlier period could be scored against its rolling window, so how "
                "often the signal stays in range is not measured."
            )
            return [
                self._normal_range(
                    signal_name,
                    f"'{signal_name}' within normal range (z-score {zscore:.2f})",
                    f"{summary}. {coverage}",
                    within / len(past) if past else UNMEASURED_CONFIDENCE,
                    source_ids,
                )
            ]

        direction = "above" if zscore > 0 else "below"
        p_value = walk_forward_p_value(past, zscore)
        return [
            self._outlier(
                signal_name,
                direction,
                f"Statistical outlier: '{signal_name}' z-score {zscore:.2f} "
                f"({direction} rolling mean)",
                f"{summary}, walk-forward p-value={p_value:.2f}.",
                1.0 - p_value,
                source_ids,
            )
        ]

    def _outlier(
        self,
        signal_name: str,
        direction: str,
        statement: str,
        rationale: str,
        confidence: float,
        source_ids: list[UUID],
    ) -> Hypothesis:
        above = direction == "above"
        return Hypothesis(
            statement=statement,
            rationale=rationale,
            status=HypothesisStatus.PENDING,
            confidence=round(confidence, 4),
            valid_until=datetime.now(UTC) + timedelta(days=self.config.validity_days),
            validation_criteria=[
                ValidationCriterion(
                    metric=f"{signal_name}_zscore",
                    operator="gt" if above else "lt",
                    threshold=self.config.threshold if above else -self.config.threshold,
                    description=f"Z-score remains {direction} threshold",
                ),
            ],
            falsification_criteria=[
                ValidationCriterion(
                    metric=f"{signal_name}_zscore",
                    operator="between",
                    threshold=(-1.0, 1.0),
                    description="Z-score returns to normal range (-1, 1)",
                ),
            ],
            competing_hypotheses=["seasonal_shift", "measurement_error"],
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
        threshold = self.config.threshold
        return Hypothesis(
            statement=statement,
            rationale=rationale,
            status=HypothesisStatus.PENDING,
            confidence=round(confidence, 4),
            valid_until=datetime.now(UTC) + timedelta(days=self.config.validity_days),
            validation_criteria=[
                ValidationCriterion(
                    metric=f"{signal_name}_zscore",
                    operator="between",
                    threshold=(-threshold, threshold),
                    description=f"Z-score stays within normal range (-{threshold}, {threshold})",
                ),
            ],
            falsification_criteria=[
                ValidationCriterion(
                    metric=f"{signal_name}_zscore",
                    operator="gt",
                    threshold=threshold,
                    description="Z-score breaks above normal range",
                ),
                ValidationCriterion(
                    metric=f"{signal_name}_zscore",
                    operator="lt",
                    threshold=-threshold,
                    description="Z-score breaks below normal range",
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
