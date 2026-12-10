"""Configuration for the finance domain plugin."""

from __future__ import annotations

from datetime import date, timedelta

from pydantic import BaseModel, Field


def _days_ago(n: int) -> str:
    return (date.today() - timedelta(days=n)).isoformat()


def _today() -> str:
    return date.today().isoformat()


class FinanceConfig(BaseModel):
    """Shared configuration for all finance pipeline stages."""

    indicators: list[str] = Field(
        default_factory=lambda: ["usd_brl", "selic"],
    )
    date_start: str = Field(default_factory=lambda: _days_ago(182))
    date_end: str = Field(default_factory=_today)
    granularity: str = "weekly"
    base_currency: str = "BRL"
    sample: bool = False
    hedge_min_probability: float = Field(default=0.15, ge=0.0, le=1.0)
    exposure_alert_min_probability: float = Field(default=0.05, ge=0.0, le=1.0)
    cost_warning_min_probability: float = Field(default=0.05, ge=0.0, le=1.0)


EXCHANGE_ALERT_THRESHOLD_PCT = 5.0
MOVE_HORIZON_PERIODS = 2
MIN_CHANGES = 8
HISTORICAL_FREQUENCY = "historical_frequency_centered"
HEURISTIC_WEIGHTS = "inverse_distance_to_baseline"

# BCB SGS series codes for each indicator
SGS_SERIES: dict[str, int] = {
    "selic": 432,
    "ipca": 433,
}

# Human-readable labels and units
INDICATOR_LABELS: dict[str, str] = {
    "usd_brl": "USD/BRL Exchange Rate",
    "selic": "SELIC Target Rate",
    "ipca": "IPCA Inflation Index",
}

INDICATOR_UNITS: dict[str, str] = {
    "usd_brl": "BRL/USD",
    "selic": "% p.a.",
    "ipca": "% m/m",
}
