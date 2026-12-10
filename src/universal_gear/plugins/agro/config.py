"""Configuration for the agro domain plugin."""

from __future__ import annotations

from datetime import date, timedelta

from pydantic import BaseModel, Field


def _days_ago(n: int) -> str:
    return (date.today() - timedelta(days=n)).isoformat()


def _today() -> str:
    return date.today().isoformat()


class AgroConfig(BaseModel):
    """Shared configuration for all agro pipeline stages."""

    commodity: str = "soja"
    region: str | None = None
    date_start: str = Field(default_factory=lambda: _days_ago(182))
    date_end: str = Field(default_factory=_today)
    sources: list[str] = Field(default_factory=lambda: ["cepea"])
    granularity: str = "weekly"
    safra: str | None = None
    uf: str | None = None
    sample: bool = False
    opportunity_min_probability: float = Field(default=0.15, ge=0.0, le=1.0)
    downside_min_probability: float = Field(default=0.15, ge=0.0, le=1.0)


MARGIN_ALERT_THRESHOLD_PCT = 5.0
MOVE_HORIZON_PERIODS = 2
MIN_CHANGES = 8
HISTORICAL_FREQUENCY = "historical_frequency_centered"
HEURISTIC_WEIGHTS = "inverse_distance_to_baseline"

SACA_60KG_TO_TON = 1000 / 60

COMMODITY_UNITS: dict[str, str] = {
    "soja": "BRL/sc60kg",
    "milho": "BRL/sc60kg",
    "cafe": "BRL/sc60kg",
    "boi": "BRL/arroba",
    "trigo": "BRL/ton",
    "algodao": "BRL/arroba",
    "arroz": "BRL/sc50kg",
}

COMMODITY_CANONICAL_UNIT: dict[str, str] = {
    "soja": "BRL/ton",
    "milho": "BRL/ton",
    "cafe": "BRL/ton",
    "boi": "BRL/arroba",
    "trigo": "BRL/ton",
    "algodao": "BRL/arroba",
    "arroz": "BRL/ton",
}
