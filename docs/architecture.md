# Universal Gear -- Architecture

Universal Gear is an open-source Python decision framework for market intelligence under uncertainty. It models a six-stage pipeline that transforms raw market observations into actionable decisions and continuously improves through a feedback loop.

---

## Component Diagram

```mermaid
graph LR
    subgraph Pipeline
        A["1. Observation<br/><i>BaseCollector</i>"]
        B["2. Compression<br/><i>BaseProcessor</i>"]
        C["3. Hypothesis<br/><i>BaseAnalyzer</i>"]
        D["4. Simulation<br/><i>BaseSimulator</i>"]
        E["5. Decision<br/><i>BaseDecider</i>"]
        F["6. Feedback<br/><i>BaseMonitor</i>"]
    end

    A -- "CollectionResult" --> B
    B -- "CompressionResult" --> C
    C -- "HypothesisResult" --> D
    D -- "SimulationResult" --> E
    E -- "DecisionResult" --> F
    F -. "FeedbackResult" .-> A
```

The dashed arrow from **Feedback** back to **Observation** represents the feedback loop: scorecards produced by the monitor stage inform subsequent collection cycles, enabling the pipeline to adapt over time.

---

## Architectural Decisions

### DA-01: Package Naming

| Aspect  | Value                                      |
|---------|--------------------------------------------|
| Package | `universal_gear`                           |
| Repo    | `universal-gear`                           |
| Import  | `from universal_gear.core.pipeline import Pipeline` |
| CLI     | `ugear`                                    |

The Python package follows PEP 8 underscore convention (`universal_gear`), while the repository uses the kebab-case convention common on GitHub (`universal-gear`). The CLI entry point is a short alias (`ugear`) for ergonomic shell usage.

---

### DA-02: Plugin System -- Strategy Pattern + Decorator Registry

Each pipeline stage defines an abstract interface (ABC). Concrete implementations are plugins registered by name.

**Registration** uses a decorator, which runs when the module is imported:

```python
from universal_gear.core.contracts import CollectionResult
from universal_gear.core.interfaces import BaseCollector
from universal_gear.core.registry import register_collector

@register_collector("name")
class MyCollector(BaseCollector):
    async def collect(self) -> CollectionResult:
        ...
```

This pattern applies uniformly to all six stage types, one decorator each (`register_collector`, `register_processor`, `register_analyzer`, `register_model`, `register_action`, `register_monitor`). Discovery of external packages through entry points is not implemented: a third-party plugin registers when its module is imported, and its classes are passed to `Pipeline` directly, without modifying Universal Gear itself.

---

### DA-03: Pipeline Orchestration

The `Pipeline` object receives one concrete plugin per stage. It passes the typed output of each stage as input to the next, validating the contracts between stages at runtime.

```python
from universal_gear.core.pipeline import Pipeline

pipeline = Pipeline(
    collector=...,
    processor=...,
    analyzer=...,
    model=...,
    action=...,
    monitor=...,
)

await pipeline.run()
```

Each stage result is a Pydantic model that validates its own fields when the stage builds it: a confidence outside [0, 1], a hypothesis without validation or falsification criteria, or a simulation with fewer than two scenarios is rejected. Between stages, `Pipeline._validate_transition` raises `StageTransitionError` only when `quality_report.reliability_score` is below 0.1 or when compression, hypothesis or decision produce no states, hypotheses or decisions; it does not check the type of a stage's output, so an output of another type goes through and fails only when the pipeline or the next stage reads an attribute it lacks, with an `AttributeError`.

---

### DA-04: Async by Default

All stage interfaces are defined as `async def` methods for uniformity, even when a particular implementation is CPU-bound.

- **Collectors** use `async def collect()` with `httpx` as the default HTTP client.
- **All other stages** follow the same `async def` signature convention.
- **Pipeline runner** is invoked via `asyncio.run(pipeline.run())` at the top level (or awaited directly when already inside an async context).

This decision avoids a split between sync and async APIs, keeps the mental model simple, and allows I/O-heavy collectors and simulators to run concurrently when the pipeline supports it in the future.

---

### DA-05: Observability

Structured observability is built in from the start, without requiring heavy external dependencies.

| Concern             | Implementation                                                                 |
|---------------------|--------------------------------------------------------------------------------|
| Structured logging  | `structlog` -- JSON output in production, pretty-printed output in development |
| Stage events        | Each stage emits typed events: `stage.started`, `stage.completed`, `stage.failed` |
| Internal metrics    | `StageMetrics` dataclass per execution (duration, success flag)                |
| External telemetry  | No Prometheus or OpenTelemetry dependency; the internal structure allows a future adapter |

The `StageMetrics` dataclass captures timing and outcome data for every stage run, making it straightforward to add an export adapter (Prometheus, OpenTelemetry, Datadog) later without changing stage code.

---

### DA-06: Configuration

Configuration is handled at two levels:

1. **Global options** -- flags of `ugear run` (`--verbose`, `--json`, `--fail-fast/--no-fail-fast`, `--output`). There is no settings object, and no environment variable or `.env` file is read.
2. **Plugin config** -- Each plugin defines its own `Config(BaseModel)` with plugin-specific fields and validation.

A declarative `pipeline.yaml` format is planned for a future release (post-MVP) to allow pipelines to be defined without writing Python code.

```yaml
# Future -- not part of MVP
pipeline:
  collector: rss
  processor: default
  analyzer: bayesian
  model: monte_carlo
  action: threshold
  monitor: basic
```

---

## Data Flow Between Stages

The pipeline is a strict linear chain with a feedback loop. Each stage consumes exactly one typed result and produces exactly one typed result.

```
 CollectionResult    CompressionResult   HypothesisResult   SimulationResult    DecisionResult     FeedbackResult
       |                   |                   |                  |                  |                  |
  [Observation] -----> [Compression] -----> [Hypothesis] -----> [Simulation] -----> [Decision] -----> [Feedback]
       ^                                                                                                 |
       |_________________________________________________________________________________________________|
                                              FeedbackResult (loop)
```

### Stage Interfaces (ABCs)

| #  | Stage        | ABC              | Method       | Input               | Output              |
|----|------------- |------------------|--------------|----------------------|----------------------|
| 1  | Observation  | `BaseCollector`  | `collect()`  | --                   | `CollectionResult`   |
| 2  | Compression  | `BaseProcessor`  | `process()`  | `CollectionResult`   | `CompressionResult`  |
| 3  | Hypothesis   | `BaseAnalyzer`   | `analyze()`  | `CompressionResult`  | `HypothesisResult`   |
| 4  | Simulation   | `BaseSimulator`  | `simulate()` | `HypothesisResult`   | `SimulationResult`   |
| 5  | Decision     | `BaseDecider`    | `decide()`   | `SimulationResult`   | `DecisionResult`     |
| 6  | Feedback     | `BaseMonitor`    | `evaluate()` | `DecisionResult`     | `FeedbackResult`     |

### Contract Details

- **CollectionResult** -- Contains raw events gathered from data sources plus a quality report (completeness, freshness, source reliability).
- **CompressionResult** -- A list of `MarketState` objects that distill the raw events into a structured, queryable representation.
- **HypothesisResult** -- A set of testable hypotheses derived from the compressed market states, each with a prior probability.
- **SimulationResult** -- Simulated scenarios plus a baseline, quantifying the range of possible outcomes for each hypothesis.
- **DecisionResult** -- A list of `DecisionObject` instances, each representing a concrete action recommendation with confidence and risk metadata.
- **FeedbackResult** -- Scorecards that evaluate past decisions against actual outcomes, feeding learning back into the next observation cycle.
