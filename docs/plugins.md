# Creating Custom Plugins for Universal Gear

Universal Gear is built around a modular plugin architecture that makes it straightforward to extend every stage of the pipeline with custom logic. This guide covers how the plugin system works, the base classes you need to implement, and how to register and distribute your plugins.

---

## 1. How the Plugin System Works

Universal Gear uses a **Strategy Pattern** with a decorator-based registry:

- Each stage of the pipeline (collector, processor, analyzer, model, action, monitor) is defined by an **abstract base class** that establishes the contract for that stage.
- **Plugins** register themselves with decorators provided by the framework, when their module is imported.
- Discovery of external packages through entry points is not implemented: a plugin from another package registers when your code imports its module.

This design means you can swap, combine, or extend pipeline stages without modifying the core framework.

---

## 2. Base Classes

All base classes live in `universal_gear.core.interfaces`. Each one is generic over a configuration type `ConfigT` (typically a Pydantic model) and defines a single async method that the pipeline calls:

| Base Class | Method Signature |
|---|---|
| `BaseCollector[ConfigT]` | `async def collect(self) -> CollectionResult` |
| `BaseProcessor[ConfigT]` | `async def process(self, collection: CollectionResult) -> CompressionResult` |
| `BaseAnalyzer[ConfigT]` | `async def analyze(self, compression: CompressionResult) -> HypothesisResult` |
| `BaseSimulator[ConfigT]` | `async def simulate(self, hypotheses: HypothesisResult) -> SimulationResult` |
| `BaseDecider[ConfigT]` | `async def decide(self, simulation: SimulationResult) -> DecisionResult` |
| `BaseMonitor[ConfigT]` | `async def evaluate(self, decision: DecisionResult) -> FeedbackResult` |

Every base class inherits from `BaseStage`, which accepts a `config: ConfigT` argument in its `__init__`. This config object is stored as `self.config` and is available throughout the plugin's lifecycle. The result types live in `universal_gear.core.contracts`.

```python
from universal_gear.core.contracts import CollectionResult
from universal_gear.core.interfaces import BaseCollector

class MyCollector(BaseCollector[MyConfig]):
    # self.config is automatically set by BaseStage.__init__
    async def collect(self) -> CollectionResult:
        ...
```

---

## 3. Registration via Decorator

For plugins that live inside the Universal Gear codebase (or in your application code), the simplest registration method is a decorator. Decorators are available from `universal_gear.core.registry`:

```python
from universal_gear.core.contracts import CollectionResult
from universal_gear.core.interfaces import BaseCollector
from universal_gear.core.registry import register_collector

@register_collector("my_source")
class MyCollector(BaseCollector[MyConfig]):
    async def collect(self) -> CollectionResult:
        ...
```

The string argument (`"my_source"`) is the **plugin name**: once the module is imported, `get_plugin("collector", "my_source")` returns the class and `list_plugins()` lists it.

### Available Decorators

| Decorator | Registers a... |
|---|---|
| `register_collector` | Collector plugin |
| `register_processor` | Processor plugin |
| `register_analyzer` | Analyzer plugin |
| `register_model` | Simulator / model plugin |
| `register_action` | Decider / action emitter plugin |
| `register_monitor` | Monitor plugin |

---

## 4. External Packages

Universal Gear does not load plugins through entry points: no entry-point group is scanned, `ugear plugins` lists only the built-in plugins and `ugear run` only runs `toy`, `agro` and `finance`. A plugin distributed as a separate package registers when your code imports its module; you then pass its classes to `Pipeline`, as in section 5.

---

## 5. Minimal Plugin Template

Below is a complete, minimal example of a custom collector plugin, from configuration to pipeline usage.

### Define the Configuration

```python
# my_plugin/config.py
from pydantic import BaseModel

class RandomSourceConfig(BaseModel):
    """Configuration for the random data source collector."""
    num_points: int = 100
    seed: int | None = None
```

### Implement the Collector

```python
# my_plugin/collector.py
import random
from datetime import datetime, timedelta, timezone

from universal_gear.core.contracts import (
    CollectionResult,
    DataQualityReport,
    RawEvent,
    SourceMeta,
    SourceType,
)
from universal_gear.core.interfaces import BaseCollector
from universal_gear.core.registry import register_collector
from my_plugin.config import RandomSourceConfig


@register_collector("random_source")
class RandomSourceCollector(BaseCollector[RandomSourceConfig]):
    """Collects randomly generated numerical data points."""

    async def collect(self) -> CollectionResult:
        if self.config.seed is not None:
            random.seed(self.config.seed)

        data_points = [random.gauss(0, 1) for _ in range(self.config.num_points)]

        source = SourceMeta(source_id="random_source", source_type=SourceType.SYNTHETIC)
        start = datetime.now(timezone.utc) - timedelta(days=len(data_points))
        events = [
            RawEvent(source=source, timestamp=start + timedelta(days=i), data={"price": value})
            for i, value in enumerate(data_points)
        ]

        return CollectionResult(
            events=events,
            quality_report=DataQualityReport(
                source=source,
                total_records=len(events),
                valid_records=len(events),
            ),
        )
```

A `CollectionResult` holds the `events` and a `quality_report`. Each point becomes a daily `RawEvent` under `price`, the signal `zscore` and `seasonal` watch by default.

### Use in a Pipeline

```python
# main.py
import asyncio

from universal_gear.core.pipeline import Pipeline
from universal_gear.stages.actions.alert import AlertConfig, ConditionalAlertEmitter
from universal_gear.stages.analyzers.seasonal import (
    SeasonalAnalyzerConfig,
    SeasonalAnomalyDetector,
)
from universal_gear.stages.models.conditional import (
    ConditionalModelConfig,
    ConditionalScenarioEngine,
)
from universal_gear.stages.monitors.backtest import BacktestConfig, BacktestMonitor
from universal_gear.stages.processors.aggregator import AggregatorConfig, AggregatorProcessor
from my_plugin.collector import RandomSourceCollector
from my_plugin.config import RandomSourceConfig

pipeline = Pipeline(
    collector=RandomSourceCollector(RandomSourceConfig(num_points=500, seed=42)),
    processor=AggregatorProcessor(AggregatorConfig()),
    analyzer=SeasonalAnomalyDetector(SeasonalAnalyzerConfig()),
    model=ConditionalScenarioEngine(ConditionalModelConfig()),
    action=ConditionalAlertEmitter(AlertConfig()),
    monitor=BacktestMonitor(BacktestConfig()),
)

result = asyncio.run(pipeline.run())
print(result.success, result.error)
```

With seed 42 the latest week does not stand out against the same phase of past cycles, so `seasonal` emits a normal-range hypothesis, whose confidence is the share of earlier weeks that stayed within the threshold of their own same phase, and the run goes through all six stages, printing `True None`. The run stops at the hypothesis transition gate, printing `False Pipeline failed at 'hypothesis': No hypotheses generated`, only when `seasonal` cannot score the latest value at all: the signal is missing or has fewer than three past cycles.

---

## 6. Existing Plugins

### Built-in (Toy / Demo)

These plugins ship with Universal Gear and are intended for testing, demos, and as reference implementations:

| Stage | Plugin Name | Class |
|---|---|---|
| Collector | `synthetic` | `SyntheticCollector` |
| Processor | `aggregator` | `AggregatorProcessor` |
| Analyzer | `seasonal` | `SeasonalAnomalyDetector` |
| Analyzer | `zscore` | `ZScoreDetector` |
| Simulator | `conditional` | `ConditionalScenarioEngine` |
| Simulator | `montecarlo` | `MonteCarloSimulator` |
| Action | `conditional_alert` | `ConditionalAlertEmitter` |
| Monitor | `backtest` | `BacktestMonitor` |

### Agro Plugin

The Agro plugin package provides a complete pipeline tailored for agricultural data analysis:

| Stage | Plugin Name | Class |
|---|---|---|
| Collector | `agrobr` | `AgrobrCollector` |
| Processor | `agro` | `AgroProcessor` |
| Analyzer | `agro` | `AgroAnalyzer` |
| Simulator | `agro` | `AgroScenarioEngine` |
| Action | `agro` | `AgroActionEmitter` |
| Monitor | `agro` | `AgroMonitor` |

### Finance Plugin

The Finance plugin connects to the Brazilian Central Bank (BCB) for macroeconomic data:

| Stage | Plugin Name | Class |
|---|---|---|
| Collector | `bcb` | `BCBCollector` |
| Processor | `finance` | `FinanceProcessor` |
| Analyzer | `finance` | `FinanceAnalyzer` |
| Simulator | `finance` | `FinanceScenarioEngine` |
| Action | `finance` | `FinanceActionEmitter` |
| Monitor | `finance` | `FinanceMonitor` |

### Scenario probabilities and decision thresholds (agro, finance)

**What the probability is.** In `agro` and `finance`, a scenario's probability is the frequency, in the window the analyzer saw, of two-week changes at least as large as the scenario's move, after subtracting the window's mean change. It measures the size of moves, not their direction: a rising series does not make "up" more likely. A hedge recommendation and an exposure alert address opposite exposures (who pays in USD, who receives in USD), so in a volatile window both can appear together; the same holds for the `agro` commercialisation opportunity and downside risk.

**Steps of 1/(n + 1).** With `n` changes in the window (about 24 with the default 26 weeks), the scenarios beyond the margin on one side add up to `(k + 1/3) / (n + 1)` when `k` changes went that far: about 1%, 5%, 9%, 13%, 17% for `k` from 0 to 4. The extra third is a pseudo-observation: a finite window cannot rule a move out, so a side never seen in the window gets about `1 / (3(n + 1))` instead of 0, and the hold decision never reads 100%. Consecutive two-week changes share a week, so one sharp weekly jump can count twice. With fewer than 10 weeks of history the plugin does not act and reports why.

**Choosing a threshold.** Act when `P >= C / L`: `C` is what acting costs when the move does not come, `L` what the move costs when you did not act, both in percent of the exposure. A worked example, where every figure is an **assumption, not data**: an importer hedging USD for 14 days with a forward pays roughly the interest differential for the period plus the bank's spread; assume 0.35% + 0.25% = 0.6%. Assume that an unhedged move beyond the 5% margin costs 6.5%. Then `C / L` is about 0.09: hedge from 9%. With an at-the-money option at an assumed premium of 1.0%, `C / L` is about 0.15. The default of 0.15 for the decisions that recommend a transaction sits at the upper end of this example; the review-type alerts cost hours, not a premium, so their `C / L` is low: 0.04 for the exposure alert and 0.03 for the cost warning. A threshold between two steps behaves like the step above it: with windows of up to about 34 weeks these two mean that one change that large in the window is enough (one change reads about 5% for a side, about 4% for the ±12.5% scenarios alone) while a side never seen stays below them, and with the default 26 weeks 0.15 means four changes. Put in your own `C` and `L` and set `hedge_min_probability`, `exposure_alert_min_probability` and `cost_warning_min_probability` in `FinanceConfig`, or `opportunity_min_probability` and `downside_min_probability` in `AgroConfig`. `ugear run` uses the defaults; to change them, build the pipeline in Python and pass the config to its stages:

```python
from universal_gear.plugins.finance.config import FinanceConfig

config = FinanceConfig(hedge_min_probability=0.09)
```

**Reading the scorecard.** A decision taken at 15% is expected to see its move in roughly one case out of seven. Judge the decisions by calibration (did the moves follow about as often as the stated probability), not by how often each one "hit".

---

## 7. Scaffolding a New Plugin

The fastest way to create a new plugin is with the CLI scaffold:

```
ugear new-plugin energy
```

This generates nine files following all project conventions: config, six stage implementations, and a test skeleton. After filling in the TODOs, validate with:

```
ugear check-plugin energy
```

For a step-by-step walkthrough, see [tutorial-first-plugin.md](tutorial-first-plugin.md).

---

## 8. Listing Registered Plugins

Universal Gear provides a CLI command to inspect which plugins are currently registered and available in your environment.

List all registered plugins across every stage:

```
ugear plugins
```

List registered plugins for a specific stage:

```
ugear plugins collector
ugear plugins processor
ugear plugins analyzer
ugear plugins model
ugear plugins action
ugear plugins monitor
```

The command imports only the built-in plugin modules, so a plugin from another package, or one created with `ugear new-plugin`, does not appear in it.
