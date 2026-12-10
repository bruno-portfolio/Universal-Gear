# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Monte Carlo scenarios are percentile bands: `probability` is the band mass instead of the percentile level, so the alert no longer acts on a 5% tail with 95% confidence
- Grid scenario probabilities (`conditional`, `agro`, `finance`) sum to 1 over the grid, with the baseline carrying the probability of its nearest grid point, and decisions act on the summed probability of the scenarios moving the same way
- The conditional model projects each variable's change against its median instead of treating levels as multipliers, and rejects a variable with no values or a median that is not positive
- No-action decisions report the probability that no actionable move happens
- `error_pct` keeps its sign, so bias is no longer equal to the mean absolute error
- Monitors no longer score decisions against invented outcomes: `backtest` checks conditions against observed values and decisions without them stay `pending`
- The seasonal detector compares each value with the same phase of past cycles (`cycle_periods` was ignored)
- Z-score analyzers use the sample standard deviation; `zscore` and the deviation checks of `agro` and `finance` report confidence from a walk-forward p-value, ranking the current deviation among those of earlier periods (each against the values before it) instead of ranking price levels, and `seasonal` from a walk-forward p-value among the same-phase deviations of earlier periods (each against the same phase of the cycles before it, phases pooled)
- The agro model derives `sensitivity` from its projection and centers the exchange effect on the configured rates
- Below-mean hypotheses of `agro` and `finance` are confirmed by a fall instead of a rise, normal-range hypotheses are falsified by a breakout in either direction, and falling-cost warnings check for a fall
- Stage summaries (terminal and CSV) count the baseline once (`baseline + N scenarios` counts only the other scenarios), and the xlsx SIMULAR sheet no longer lists the baseline twice
- `ugear run finance --sample` runs offline on a bundled BCB snapshot (PTAX and SGS 432/433, Apr–Sep 2026) instead of ignoring the flag and calling the BCB APIs; the monitor skips the PTAX probe in sample mode
- `finance` reads SELIC from the Copom target series (SGS 432, % p.a.) instead of the daily rate (SGS 11, % per day)
- `finance` scenarios are named by their USD/BRL and SELIC levels instead of by the grid median, so names are unique and a scenario below the baseline is no longer called a USD strengthening
- Trend hypotheses of `agro` and `finance` report as confidence one minus the chance that a random walk makes the same run (0.5 over three periods) instead of scaling with the size of the move
- The `finance` volatility spike reports confidence from the conformal p-value of the latest return
- The `finance` volatility spike compares the latest return with the sample standard deviation of past returns
- Normal-range hypotheses of `agro` and `finance` report as confidence the walk-forward coverage of their own criterion instead of a fixed 0.8, or 0.5 when there are too few states to measure it
- `DistributionSpec` defaults to a neutral multiplier of `base_price` (mean 1.0, std 0.1), since Monte Carlo samples are multipliers; the old mean 0.0 projected a price near zero and the old std 1.0 produced negative prices
- `universal_gear.__version__` reports 0.2.0, matching the package metadata
- `agro` and `finance` monitors attach source degradations to every scorecard, and the terminal panel and xlsx dashboard count each degraded source once
- The xlsx OBSERVAR sheet shows one column per collected field with its raw value, instead of empty description, value and unit columns
- The decision panel reports how many scenarios each group covers instead of an "N of M scenarios" total that counted decisions
- Docs: Python examples run against the current API: pipelines are built from stage instances (`Pipeline.from_config` and `from universal_gear import Pipeline` do not exist), `CollectionResult` is imported from `universal_gear.core.contracts`, and the custom collector returns `events` and `quality_report`
- Docs: plugin tables use the registered names (`seasonal`, `conditional`, `agro`, `finance`) and the quickstart lists plugins with `ugear plugins`
- `ugear run --help` lists `finance` and no longer offers a YAML path, which `run` never accepted
- Docs: the `backtest` monitor's `predicted` is the condition threshold, so `error_pct` measures the projection only with `conditional_alert`; with fixed margins the hit is the metric to read
- README and quickstart sample outputs match `ugear run agro --sample` and `ugear run toy`
- Docs: `BaseSimulator.simulate` takes `hypotheses`, the built-in plugin table lists `zscore` and `montecarlo`, and DA-03 describes what the pipeline checks between stages instead of promising a type check
- Docs: the tutorial's collector test runs offline with `httpx.MockTransport`, the xlsx DASHBOARD sheet is described as the export writes it, and the README sample output names `ugear run agro --sample`
- The track record writes "1 degradation" in the singular
- `ZScoreAnalyzerConfig.window_size` rejects values below 3, which never flagged anything (1–2) or silently used the whole series (0)
- Stage summaries (terminal and CSV) use the singular for one item ("1 hypothesis", "1 decision", "1 scorecard")
- Docs: the use-cases guide describes each xlsx sheet as an instruction line, a header and one row per item
- The decision panel uses the singular for one scenario or one decision ("1 scenario projects …", "1 of 3 decisions recommends action")
- `ugear run agro` works with agrobr 2.x: the collector no longer passes the private `_moeda` argument that agrobr 2.0 removed, which made every live run stop at the observation stage; the unused `AgroConfig.currency` field is removed (configs that still set it keep loading)
- The `agro` downside alert no longer requires a medium-risk scenario, which no scenario of the default grid reaches
- The `agro` commercialisation opportunity recommends holding volume to forward sell or fix at the projected level instead of fixing the price now, and its costs of error describe that position (volume left unpriced if the rise does not come, the rise given up if sold or fixed at the baseline)
- The `finance` baseline labels a SELIC or exchange rate that was not collected as configured instead of current, and the normal-range rationale counts weeks instead of states
- `zscore` and `seasonal` emit a normal-range hypothesis when the latest value is not unusual, with the share of earlier periods that stayed within the threshold as confidence, so a calm series no longer stops the pipeline with "No hypotheses generated"; a history with no spread gives a 0.5-confidence hypothesis instead of none

### Added

- `ValidationCriterion.holds`, `Condition.holds` and `Hypothesis.evaluate` judge criteria and hypotheses against observed values
- `HypothesisResult.history` carries the full series of each signal the `agro` and `finance` analyzers saw, so their models can measure past moves
- `Scenario.interval_method`; `agro` and `finance` intervals are the projection scaled by the empirical 5% and 95% quantiles of the centered changes, or a fixed band (`fixed_volatility`) without enough history

### Changed

- `BacktestConfig` takes `actuals` (metric to observed value); `seed`, `simulated_noise` and `use_simulated_actuals` were removed
- `ugear run toy` uses the z-score detector
- The track record shows pending decisions instead of a hit rate when no outcome was observed
- Docs no longer promise entry-point discovery of external plugins, which was never implemented, and the empty `universal_gear.collectors` entry-point table is removed from `pyproject.toml`
- `agro` and `finance` scenario probabilities are the historical frequency of centered two-week changes of the observed series (`historical_frequency_centered`): they measure how large moves have been, not their direction; with fewer than 8 changes the heuristic grid weights stay (`inverse_distance_to_baseline`); one pseudo-observation split across the three sides keeps any side from reading as impossible
- `agro` and `finance` actions issue a report instead of acting when scenario probabilities are heuristic grid weights (history shorter than 10 weekly states)
- **Breaking:** `FinanceModelConfig.exchange_scenarios` and `selic_scenarios` (absolute levels) are replaced by `exchange_moves_pct` (percent of the observed rate, default −12.5/−7.5/0/+7.5/+12.5) and `selic_moves_pp` (percentage points of the baseline target, default −1/0/+1), so the grid follows the observed levels; the old names are rejected
- The minimum probability to act is set per decision type in `FinanceConfig` (hedge 0.15, exposure alert 0.04, cost warning 0.03) and `AgroConfig` (opportunity 0.15, downside 0.15) instead of a fixed 0.3
- `agro` and `finance` collect 26 weeks by default (was 90 days), so scenario probabilities rest on about 24 two-week changes; the bundled `finance` sample covers April–September 2026
- `finance` collects SELIC (SGS 432) by default

### Removed

- The unused `UniversalGearSettings` and the `pydantic-settings` and `pyyaml` dependencies; nothing read them

## [0.2.0] - 2026-02-08

### Added

- `finance` pipeline for Brazilian macroeconomic data (USD/BRL, SELIC, IPCA) via BCB
- CLI decision panels with Rich output (`--decisions-only`, `--all`, `--output json/csv`)
- Grouped decision output: similar decisions collapsed with summary, drivers, confidence/risk ranges
- `ugear new-plugin <name>` scaffold generator (9 files, working skeleton)
- `ugear check-plugin <name>` interface contract validator
- `ugear template` spreadsheet generator for non-programmers (7-tab xlsx with guided example)
- `ugear import-sheet` to convert filled spreadsheets to pipeline-compatible JSON
- `--sample` flag for offline pipeline runs with fixture data
- Track record display with hit rate and historical accuracy
- Optional `[sheets]` dependency group for openpyxl
- Tutorial: "Your First Plugin" step-by-step guide
- Use-cases documentation for five personas
- Bilingual documentation: all docs available in English and Portuguese (pt-BR)
- 223 tests covering all new features

### Changed

- Upgraded minimum ruff to 0.5 in dev dependencies
- README rewritten for accessibility (bilingual, non-programmer sections)
- Documentation expanded: cli.md, plugins.md, quickstart.md, architecture.md

## [0.1.0] - 2026-02-08

### Added

- 6-stage async pipeline: Observation, Compression, Hypothesis, Simulation, Decision, Feedback
- Pydantic v2 typed contracts at every stage boundary
- Plugin registry with decorator registration (`@register_collector`, `@register_processor`, etc.)
- ~~Setuptools `entry_points` support for external plugins~~ (never implemented: only an empty entry-point table shipped, removed in [Unreleased])
- Built-in `toy` pipeline with synthetic data (fully offline, deterministic)
- Built-in `agro` pipeline for Brazilian agricultural market intelligence via agrobr
- CLI commands: `ugear run toy`, `ugear run agro`, `ugear plugins` (listed here as `ugear plugins list`, which filters by a stage named "list")
- structlog observability across the full pipeline
- Rich terminal output with progress display
- Transition validation between pipeline stages
- fail-fast and continue-on-error pipeline modes
- 118 tests with full coverage across all stages
- Bilingual documentation (English and Portuguese)

[0.2.0]: https://github.com/bruno-portfolio/Universal-Gear/releases/tag/v0.2.0
[0.1.0]: https://github.com/bruno-portfolio/Universal-Gear/releases/tag/v0.1.0
