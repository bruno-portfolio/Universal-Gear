# Use Cases -- Who is Universal Gear for?

Universal Gear is a decision framework, not a dashboard. It does not just show you data -- it tells you what the data means, what could happen next, and what you should consider doing about it. This guide shows how different professionals can use it today, without writing a single line of code.

---

## 1. The Commodity Analyst

**Scenario**: You track soy, corn, or coffee prices weekly and need to decide when to buy, sell, or hedge.

**Without Universal Gear**: You check the CEPEA website, copy numbers into Excel, eyeball the trend, and go with gut feeling. If someone asks why you made that call, you shrug.

**With Universal Gear**:

```bash
ugear run agro
```

The tool fetches real price data from CEPEA, compresses daily noise into weekly patterns, detects trends, projects scenarios, and produces concrete recommendations -- all in one command. `ugear run agro --sample` runs the same pipeline offline on the bundled sample data (90 daily soy prices, July to early November 2024) and prints:

```
+-------------- Universal Gear - agro pipeline ---------------+
| OK   Observation     90 events | reliability: 0.85    0.0s  |
| OK   Compression     18 states | weekly               0.0s  |
| OK   Hypothesis      1 hypothesis                     0.0s  |
| OK   Simulation      baseline + 27 scenarios          0.0s  |
| OK   Decision        1 decision | report              0.0s  |
| OK   Feedback        1 scorecard | pending            0.0s  |
+------------------- SUCCESS - total: 0.0s -------------------+
```

What each line means:

- **90 events with 0.85 reliability** -- every record in the sample passed validation. The 0.85 is a fixed score given to the bundled sample; a live run scores the share of CEPEA records that passed. A reliability score below 0.10 would halt the pipeline entirely.
- **18 weekly states** -- the tool compressed daily price noise into weekly patterns. Instead of staring at 90 individual data points, you now have 18 clean, comparable periods.
- **1 hypothesis** -- on this sample the price shows no deviation from the recent mean and no persistent trend, so the hypothesis is that it stays within its normal range; its 44% confidence is how often the price stayed within 1.5 standard deviations of the mean of the prices before it (7 of 16 weeks). On other data it can be a price trend or a deviation from the recent mean. This is a testable claim, not a guess -- it comes with validation and falsification criteria.
- **27 scenarios** -- it projected what could happen next by combining exchange rate assumptions (BRL/USD), harvest yield estimates, and export premium levels. Each scenario has a probability, a confidence interval, and a risk level. The probabilities and intervals are measured from the 16 two-week changes of the 18 weekly prices; with fewer than 10 weeks of history the plugin issues a "Not enough history" report instead of deciding.
- **1 decision** -- no group of scenarios moving the same way reaches the minimum probability of its decision type: beyond the 5% margin the scenarios add up to about 2% upward and 8% downward, against a minimum of 15% on each side. So the recommendation is to hold and keep monitoring, with 90% confidence, the probability that no such move happens. When a group does reach it, each decision names its scenario, the projected price against the baseline and the combined probability of the move, and includes the cost of being wrong in both directions.
- **1 scorecard** -- one per decision, marked pending: the agro monitor has no observed outcome yet, so it does not score them. Once observed values exist (for example through the backtest monitor's `actuals`), the feedback stage reports hit rate, mean absolute error and signed bias.

**For your BI dashboard**: Export the full result as structured JSON for import into Excel, Power BI, or any other tool:

```bash
ugear run agro --output json > agro_decisions.json
```

---

## 2. The Financial / Macro Analyst

**Scenario**: You monitor USD/BRL, SELIC, inflation, and commodity-linked assets. You need to flag risks to your team before the Monday meeting.

**Without Universal Gear**: You check the Central Bank website, scan Bloomberg, manually build a slide deck, and hope you did not miss a signal buried in the noise.

**With Universal Gear**:

```bash
ugear run finance
```

The `finance` pipeline applies the same six-stage logic to macroeconomic data:

- **Observation** -- Collects the USD/BRL exchange rate (PTAX) and the SELIC target rate from the BCB; IPCA inflation can be added to `FinanceConfig.indicators`.
- **Compression** -- Normalizes heterogeneous indicators into comparable time windows.
- **Hypothesis** -- Detects anomalies such as "USD/BRL rate 2.3 std devs above recent mean" (the latest weekly rate against the mean and standard deviation of all earlier weeks in the window), three weekly values in a row that only rise or only fall, and USD/BRL volatility spikes, and frames them as testable claims; when none shows up, it states that USD/BRL is within its normal range.
- **Simulation** -- Projects 15 scenarios by combining five USD/BRL levels (from -12.5% to +12.5% around the observed rate) with three SELIC levels (-1, 0 and +1 percentage point around the observed target). Each scenario gets a probability, measured from the two-week moves in the window, and a risk level set by the size of its exchange-rate move.
- **Decision** -- Emits four types of decision, each with a confidence score and a cost-of-error estimate: a hedge recommendation (`recommendation`: protect BRL costs against a USD rise) when the scenarios with USD/BRL more than 5% above the baseline add up to the minimum probability of that type; an exposure alert (`alert`: review USD receivables and export pricing) when those more than 5% below do; a cost impact warning (`trigger`: review import budgets and supplier contracts) when the high-risk scenarios (USD/BRL more than 10% from the baseline) that move a composite cost index (60% exchange rate, 40% SELIC) by 5% or more do; and otherwise a report (`report`): no actionable signal, or too little history (fewer than 10 weeks) to measure the moves.
- **Feedback** -- Keeps each decision pending until its observed outcome is available and checks the BCB source for drift.

The output format is identical to the agro pipeline. The same Rich panel, the same six stages, the same JSON export. If you already know how to read agro output, you know how to read finance output.

> **Note**: The `finance` pipeline is fully implemented with data from BCB (Brazilian Central Bank). Run `ugear run finance` to try it, or `ugear run finance --sample` to run it offline on a bundled BCB snapshot.

---

## 3. The Business Intelligence Analyst

**Scenario**: You build dashboards in Power BI or Tableau. Your boss asks "so what does this data mean?" and you realize your dashboard shows **what happened** but not **what to do about it**.

**The problem**: Traditional BI tools are descriptive. They visualize historical data. They do not generate hypotheses, project scenarios, or recommend actions. That reasoning layer is usually done ad hoc in someone's head -- undocumented and unreproducible.

**With Universal Gear**: Universal Gear is the reasoning layer between your data source and your dashboard. It takes raw observations, runs them through a structured analytical pipeline, and outputs machine-readable decisions that your dashboard can display alongside the raw metrics.

Here is a practical workflow:

```bash
# Run the pipeline and export structured JSON
ugear run agro --output json > decisions.json

# Import decisions.json into Power BI as a data source
```

The JSON output contains every stage's result: raw events, compressed states, hypotheses with confidence scores, simulated scenarios with probabilities, and decisions with risk levels and cost-of-error estimates. Your dashboard can now show:

- A trend chart (from the compression stage)
- Active hypotheses and their confidence levels (from the hypothesis stage)
- A scenario comparison table with probabilities (from the simulation stage)
- Recommended actions with risk indicators (from the decision stage)
- A historical accuracy tracker (from the feedback stage)

**Scheduled execution**: Run Universal Gear as a cron job or scheduled task. Each run produces a fresh JSON file. Point your dashboard at the output directory, and it refreshes automatically with new hypotheses and recommendations every cycle.

```bash
# Example: run every Monday at 7:00 AM
0 7 * * 1  ugear run agro --output json > /data/agro_latest.json
```

The full JSON schema for every stage is documented in [contracts.md](contracts.md).

---

## 4. The Developer / Data Engineer

**Scenario**: You want to build a custom decision pipeline for your domain -- logistics, energy pricing, inventory management, or anything else where structured reasoning over noisy data would help.

**Universal Gear gives you**: A typed, validated, six-stage pipeline with contracts between every stage. You implement the domain logic; the framework handles orchestration, validation, observability, and feedback.

The plugin system follows a simple pattern. Here is a collector:

```python
from universal_gear.core.contracts import CollectionResult
from universal_gear.core.interfaces import BaseCollector
from universal_gear.core.registry import register_collector

@register_collector("my_domain")
class MyCollector(BaseCollector[MyConfig]):
    async def collect(self) -> CollectionResult:
        ...
```

Every stage has the same structure: a base class, a registration decorator, a typed input, and a typed output. The six decorators are `register_collector`, `register_processor`, `register_analyzer`, `register_model`, `register_action`, and `register_monitor`.

External plugins can live in a separate package: importing their module registers them, and their classes go straight into `Pipeline` -- no changes to Universal Gear required. Discovery through entry points is not implemented.

For a complete walkthrough, see [plugins.md](plugins.md). For the data contracts between stages, see [contracts.md](contracts.md). For installation and first run, see [quickstart.md](quickstart.md).

---

## 5. The Non-Programmer

**Scenario**: You make recurring decisions at work -- purchasing supplies, setting prices, choosing vendors -- but you don't write code. You want a structured way to think through decisions instead of going with gut feeling.

**With Universal Gear**: Ask someone technical to run the pipeline and export results as a spreadsheet:

```bash
ugear run agro --sample --output xlsx
```

This creates a `.xlsx` file with seven tabs -- one per pipeline stage plus a dashboard. Open it in Excel or Google Sheets. Each stage tab starts with an instruction line describing it and a row of column headers, followed by the pipeline results for that stage, one per row. The DASHBOARD tab sums up the run: total and actionable decisions, hit rate and mean absolute percentage error of the scored predictions (N/A while every decision is pending an observed outcome), number of degraded sources, total duration and pipeline status.

You don't need to fill anything in. The pipeline already ran, collected data, detected trends, projected scenarios, and generated recommendations. Your job is to review the decisions tab, compare the scenarios, and act on the alerts.

No programming, no APIs. Just open the generated spreadsheet and explore the results.

---

## 6. Future: The Healthcare Analyst

**Scenario**: You work in epidemiological monitoring or hospital capacity planning. You need to detect outbreaks early, project bed occupancy, and recommend resource allocation -- based on data, not intuition.

**How it would work**: The Universal Gear pipeline is domain-agnostic. The same six stages that analyze soy prices can analyze epidemiological data:

- **Observation** -- A `saude` collector fetches notification data from DATASUS or state health department APIs.
- **Compression** -- Normalizes case counts by epidemiological week and region, adjusting for reporting delays.
- **Hypothesis** -- Detects anomalies: "Dengue notifications in Minas Gerais are 2.8 standard deviations above the 5-year seasonal mean."
- **Simulation** -- Projects scenarios: "If the current trajectory holds, hospital capacity in Belo Horizonte reaches 90% within 3 weeks."
- **Decision** -- Emits alerts: "Consider activating contingency beds in the metropolitan region. Confidence: 0.74. Risk level: high."
- **Feedback** -- Evaluates whether last cycle's outbreak alerts materialized, updates the baseline, and adjusts detection thresholds.

**This plugin does not exist yet** -- but the architecture is ready for it. The contracts, validation gates, and feedback loop are all in place. A `saude` plugin would need to implement six classes (one per stage) following the same pattern as the existing `agro` plugin.

Want to build it? Start with [plugins.md](plugins.md).

---

## Quick Reference

| Persona | Command | What you get |
|---|---|---|
| Commodity Analyst | `ugear run agro` | Price trend hypotheses, forward-selling recommendations, risk alerts |
| Financial Analyst | `ugear run finance` | Exchange rate and rate-path scenarios, hedging alerts |
| BI Analyst | `ugear run agro --output json` | Structured JSON for dashboard integration |
| Non-Programmer | `ugear run <pipeline> --output xlsx` | Pipeline results exported as 7-tab xlsx report |
| Developer | `pip install -e ".[dev]"` | Full plugin SDK, typed contracts, test harness |
| Healthcare Analyst | `ugear run saude` | Outbreak detection, capacity projections (future) |

---

## Next Steps

- [quickstart.md](quickstart.md) -- Install Universal Gear and run your first pipeline in under five minutes.
- [cli.md](cli.md) -- Full CLI reference for all commands and options.
- [architecture.md](architecture.md) -- How the six-stage pipeline works under the hood.
- [contracts.md](contracts.md) -- Complete schema reference for every stage's input and output.
- [plugins.md](plugins.md) -- Build and distribute your own domain plugin.
