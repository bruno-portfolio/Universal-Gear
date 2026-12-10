"""Monte Carlo simulation — sampling-based scenario generation."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from uuid import UUID
from pydantic import BaseModel, Field

from universal_gear.core.contracts import (
    Assumption,
    HypothesisResult,
    RiskLevel,
    Scenario,
    SimulationResult,
)
from universal_gear.core.interfaces import BaseSimulator
from universal_gear.core.registry import register_model

DEFAULT_N_ITERATIONS = 10_000
DEFAULT_PERCENTILE_LOW = 0.05
DEFAULT_PERCENTILE_HIGH = 0.95
RISK_CRITICAL_THRESHOLD = 0.5
RISK_HIGH_THRESHOLD = 0.3
RISK_MEDIUM_THRESHOLD = 0.15


class DistributionSpec(BaseModel):
    """Specification for a random variable's distribution.

    Samples are multipliers of ``base_price``: a mean of 1.0 means no change, and ``std`` is
    relative, so 0.1 moves the price by 10% of ``base_price`` per unit of sensitivity weight.
    """

    dist_type: str = "normal"
    mean: float = 1.0
    std: float = 0.1
    low: float | None = None
    high: float | None = None


class MonteCarloModelConfig(BaseModel):
    """Configuration for Monte Carlo simulation."""

    n_iterations: int = DEFAULT_N_ITERATIONS
    distributions: dict[str, DistributionSpec] = Field(default_factory=dict)
    seed: int = 42
    percentiles: tuple[float, float] = (DEFAULT_PERCENTILE_LOW, DEFAULT_PERCENTILE_HIGH)
    base_price: float = 100.0
    sensitivity_weights: dict[str, float] = Field(default_factory=dict)


@register_model("montecarlo")
class MonteCarloSimulator(BaseSimulator[MonteCarloModelConfig]):
    """Generates scenarios by sampling from configured distributions.

    The configured percentiles split the sampled prices into three bands: below the low percentile
    (pessimistic), between the two (baseline) and above the high one (optimistic). Each scenario
    describes its band: probability mass as probability, median as projection and range as
    confidence interval, so the three probabilities sum to one.
    """

    async def simulate(self, hypotheses: HypothesisResult) -> SimulationResult:
        rng = np.random.default_rng(self.config.seed)
        source_ids = [h.hypothesis_id for h in hypotheses.hypotheses]

        samples = self._draw_samples(rng)
        prices = self._compute_prices(samples)

        p_low, p_high = self.config.percentiles
        pessimistic = self._make_scenario(
            "pessimistic",
            prices,
            (0.0, p_low),
            samples,
            source_ids,
            description=f"Monte Carlo outcomes below p{p_low * 100:g}",
        )
        baseline = self._make_scenario(
            "baseline (central band)",
            prices,
            (p_low, p_high),
            samples,
            source_ids,
            description=f"Monte Carlo outcomes between p{p_low * 100:g} and p{p_high * 100:g}",
        )
        optimistic = self._make_scenario(
            "optimistic",
            prices,
            (p_high, 1.0),
            samples,
            source_ids,
            description=f"Monte Carlo outcomes above p{p_high * 100:g}",
        )

        return SimulationResult(
            scenarios=[pessimistic, baseline, optimistic],
            baseline=baseline,
        )

    def _draw_samples(self, rng: np.random.Generator) -> dict[str, np.ndarray]:
        samples: dict[str, np.ndarray] = {}
        for name, spec in self.config.distributions.items():
            match spec.dist_type:
                case "normal":
                    samples[name] = rng.normal(spec.mean, spec.std, self.config.n_iterations)
                case "uniform":
                    low = spec.low if spec.low is not None else spec.mean - spec.std
                    high = spec.high if spec.high is not None else spec.mean + spec.std
                    samples[name] = rng.uniform(low, high, self.config.n_iterations)
                case _:
                    samples[name] = rng.normal(spec.mean, spec.std, self.config.n_iterations)
        return samples

    def _compute_prices(self, samples: dict[str, np.ndarray]) -> np.ndarray:
        prices = np.full(self.config.n_iterations, self.config.base_price)
        for name, values in samples.items():
            weight = self.config.sensitivity_weights.get(name, 0.0)
            prices = prices + weight * (values - 1.0) * self.config.base_price
        return prices

    def _make_scenario(
        self,
        name: str,
        prices: np.ndarray,
        band: tuple[float, float],
        samples: dict[str, np.ndarray],
        source_ids: list[UUID],
        *,
        description: str,
    ) -> Scenario:
        assumptions = [
            Assumption(
                variable=var_name,
                assumed_value=round(float(np.mean(vals)), 4),
                justification=f"Monte Carlo mean of {self.config.n_iterations} samples",
            )
            for var_name, vals in samples.items()
        ]

        low, high = band
        price = float(np.quantile(prices, (low + high) / 2))
        ci_low, ci_high = (float(q) for q in np.quantile(prices, [low, high]))

        deviation = abs(price - self.config.base_price) / self.config.base_price
        risk = self._assess_risk(deviation)

        return Scenario(
            name=name,
            description=description,
            assumptions=assumptions,
            projected_outcome={"price": round(price, 2)},
            confidence_interval=(round(ci_low, 2), round(ci_high, 2)),
            probability=round(high - low, 4),
            probability_method="monte_carlo_band_mass",
            risk_level=risk,
            sensitivity=dict(self.config.sensitivity_weights),
            source_hypotheses=source_ids,
        )

    def _assess_risk(self, deviation: float) -> RiskLevel:
        if deviation > RISK_CRITICAL_THRESHOLD:
            return RiskLevel.CRITICAL
        if deviation > RISK_HIGH_THRESHOLD:
            return RiskLevel.HIGH
        if deviation > RISK_MEDIUM_THRESHOLD:
            return RiskLevel.MEDIUM
        return RiskLevel.LOW
