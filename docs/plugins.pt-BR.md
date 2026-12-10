# Criando Plugins Personalizados para o Universal Gear

*[Read in English](plugins.md)*

O Universal Gear é construído em torno de uma arquitetura modular de plugins que torna simples estender cada estágio do pipeline com lógica personalizada. Este guia aborda como o sistema de plugins funciona, as classes base que você precisa implementar e como registrar e distribuir seus plugins.

---

## 1. Como o Sistema de Plugins Funciona

O Universal Gear utiliza um **Strategy Pattern** com um registro baseado em decorators:

- Cada estágio do pipeline (collector, processor, analyzer, model, action, monitor) é definido por uma **classe base abstrata** que estabelece o contrato para aquele estágio.
- **Plugins** se registram por meio de decorators fornecidos pelo framework, quando seu módulo é importado.
- A descoberta de pacotes externos via entry points não está implementada: um plugin de outro pacote se registra quando o seu código importa o módulo dele.

Esse design significa que você pode trocar, combinar ou estender estágios do pipeline sem modificar o núcleo do framework.

---

## 2. Classes Base

Todas as classes base residem em `universal_gear.core.interfaces`. Cada uma é genérica sobre um tipo de configuração `ConfigT` (tipicamente um modelo Pydantic) e define um único método assíncrono que o pipeline invoca:

| Classe Base | Assinatura do Método |
|---|---|
| `BaseCollector[ConfigT]` | `async def collect(self) -> CollectionResult` |
| `BaseProcessor[ConfigT]` | `async def process(self, collection: CollectionResult) -> CompressionResult` |
| `BaseAnalyzer[ConfigT]` | `async def analyze(self, compression: CompressionResult) -> HypothesisResult` |
| `BaseSimulator[ConfigT]` | `async def simulate(self, hypotheses: HypothesisResult) -> SimulationResult` |
| `BaseDecider[ConfigT]` | `async def decide(self, simulation: SimulationResult) -> DecisionResult` |
| `BaseMonitor[ConfigT]` | `async def evaluate(self, decision: DecisionResult) -> FeedbackResult` |

Toda classe base herda de `BaseStage`, que aceita um argumento `config: ConfigT` em seu `__init__`. Esse objeto de configuração é armazenado como `self.config` e fica disponível durante todo o ciclo de vida do plugin. Os tipos de resultado ficam em `universal_gear.core.contracts`.

```python
from universal_gear.core.contracts import CollectionResult
from universal_gear.core.interfaces import BaseCollector

class MyCollector(BaseCollector[MyConfig]):
    # self.config is automatically set by BaseStage.__init__
    async def collect(self) -> CollectionResult:
        ...
```

---

## 3. Registro via Decorator

Para plugins que residem dentro do código-fonte do Universal Gear (ou no código da sua aplicação), o método de registro mais simples é um decorator. Os decorators estão disponíveis em `universal_gear.core.registry`:

```python
from universal_gear.core.contracts import CollectionResult
from universal_gear.core.interfaces import BaseCollector
from universal_gear.core.registry import register_collector

@register_collector("my_source")
class MyCollector(BaseCollector[MyConfig]):
    async def collect(self) -> CollectionResult:
        ...
```

O argumento de string (`"my_source"`) é o **nome do plugin**: depois que o módulo é importado, `get_plugin("collector", "my_source")` devolve a classe e `list_plugins()` a lista.

### Decorators Disponíveis

| Decorator | Registra um... |
|---|---|
| `register_collector` | Plugin de coleta (Collector) |
| `register_processor` | Plugin de processamento (Processor) |
| `register_analyzer` | Plugin de análise (Analyzer) |
| `register_model` | Plugin de simulação / modelo (Simulator) |
| `register_action` | Plugin de decisão / emissor de ações (Decider) |
| `register_monitor` | Plugin de monitoramento (Monitor) |

---

## 4. Pacotes Externos

O Universal Gear não carrega plugins via entry points: nenhum grupo de entry points é escaneado, o `ugear plugins` lista só os plugins integrados e o `ugear run` só executa `toy`, `agro` e `finance`. Um plugin distribuído como pacote separado se registra quando o seu código importa o módulo dele; depois você passa as classes dele ao `Pipeline`, como na seção 5.

---

## 5. Template Mínimo de Plugin

Abaixo está um exemplo completo e mínimo de um plugin de coleta personalizado, desde a configuração até o uso no pipeline.

### Defina a Configuração

```python
# my_plugin/config.py
from pydantic import BaseModel

class RandomSourceConfig(BaseModel):
    """Configuration for the random data source collector."""
    num_points: int = 100
    seed: int | None = None
```

### Implemente o Collector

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

Um `CollectionResult` traz os `events` e um `quality_report`. Cada ponto vira um `RawEvent` diário em `price`, o sinal que o `zscore` e o `seasonal` observam por padrão.

### Use no Pipeline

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

Com a seed 42, a última semana não se destaca contra a mesma fase dos ciclos anteriores, então o `seasonal` emite uma hipótese de faixa normal, cuja confiança é a fração das semanas anteriores que ficaram dentro do limite em relação à própria mesma fase, e a execução passa pelos seis estágios, imprimindo `True None`. A execução só para na verificação de transição da hipótese, imprimindo `False Pipeline failed at 'hypothesis': No hypotheses generated`, quando o `seasonal` não consegue medir o último valor: o sinal está ausente ou tem menos de três ciclos anteriores.

---

## 6. Plugins Existentes

### Integrados (Demonstração / Teste)

Estes plugins acompanham o Universal Gear e são destinados a testes, demonstrações e como implementações de referência:

| Estágio | Nome do Plugin | Classe |
|---|---|---|
| Collector | `synthetic` | `SyntheticCollector` |
| Processor | `aggregator` | `AggregatorProcessor` |
| Analyzer | `seasonal` | `SeasonalAnomalyDetector` |
| Analyzer | `zscore` | `ZScoreDetector` |
| Simulator | `conditional` | `ConditionalScenarioEngine` |
| Simulator | `montecarlo` | `MonteCarloSimulator` |
| Action | `conditional_alert` | `ConditionalAlertEmitter` |
| Monitor | `backtest` | `BacktestMonitor` |

### Plugin Agro

O pacote de plugins Agro fornece um pipeline completo voltado para análise de dados agrícolas:

| Estágio | Nome do Plugin | Classe |
|---|---|---|
| Collector | `agrobr` | `AgrobrCollector` |
| Processor | `agro` | `AgroProcessor` |
| Analyzer | `agro` | `AgroAnalyzer` |
| Simulator | `agro` | `AgroScenarioEngine` |
| Action | `agro` | `AgroActionEmitter` |
| Monitor | `agro` | `AgroMonitor` |

### Plugin Finance

O plugin Finance conecta-se ao Banco Central do Brasil (BCB) para dados macroeconômicos:

| Estágio | Nome do Plugin | Classe |
|---|---|---|
| Collector | `bcb` | `BCBCollector` |
| Processor | `finance` | `FinanceProcessor` |
| Analyzer | `finance` | `FinanceAnalyzer` |
| Simulator | `finance` | `FinanceScenarioEngine` |
| Action | `finance` | `FinanceActionEmitter` |
| Monitor | `finance` | `FinanceMonitor` |

### Probabilidades dos cenários e limiares de decisão (agro, finance)

**O que é a probabilidade.** No `agro` e no `finance`, a probabilidade de um cenário é a frequência, na janela que o analisador viu, de variações de duas semanas pelo menos tão grandes quanto o movimento do cenário, depois de subtrair a variação média da janela. Ela mede o tamanho dos movimentos, não a direção: uma série em alta não torna a "alta" mais provável. Recomendação de hedge e alerta de exposição tratam de exposições opostas (quem paga em USD, quem recebe em USD), então numa janela volátil os dois podem aparecer juntos; o mesmo vale para a oportunidade de comercialização e o risco de queda do `agro`.

**Degraus de 1/(n + 1).** Com `n` variações na janela (cerca de 24 com as 26 semanas padrão), os cenários além da margem de um lado somam `(k + 1/3) / (n + 1)` quando `k` variações foram tão longe: cerca de 1%, 5%, 9%, 13%, 17% para `k` de 0 a 4. O terço extra é uma pseudo-observação: uma janela finita não descarta um movimento, então um lado nunca visto na janela recebe cerca de `1 / (3(n + 1))` em vez de 0, e a decisão de manter nunca mostra 100%. Variações de duas semanas consecutivas compartilham uma semana, então um único salto semanal forte pode contar duas vezes. Com menos de 10 semanas de histórico o plugin não age e informa o motivo.

**Escolhendo um limiar.** Aja quando `P >= C / L`: `C` é o custo de agir quando o movimento não vem, `L` o custo do movimento quando você não agiu, os dois em percentual da exposição. Um exemplo, em que todo número é uma **suposição, não um dado**: um importador que faz hedge de USD por 14 dias com um termo paga aproximadamente o diferencial de juros do período mais o spread do banco; suponha 0,35% + 0,25% = 0,6%. Suponha que um movimento sem hedge além da margem de 5% custe 6,5%. Então `C / L` fica em cerca de 0,09: faça hedge a partir de 9%. Com uma opção no dinheiro a um prêmio suposto de 1,0%, `C / L` fica em cerca de 0,15. O padrão de 0,15 para as decisões que recomendam uma transação fica no topo desse exemplo; os alertas de revisão custam horas, não um prêmio, então o `C / L` deles é baixo: 0,04 para o alerta de exposição e 0,03 para o aviso de custo. Um limiar entre dois degraus se comporta como o degrau acima dele: com janelas de até cerca de 34 semanas, esses dois significam que uma variação daquele tamanho na janela basta (uma variação dá cerca de 5% para um lado, cerca de 4% para os cenários de ±12,5% sozinhos), enquanto um lado nunca visto fica abaixo deles, e com as 26 semanas padrão 0,15 significa quatro variações. Coloque o seu `C` e o seu `L` e ajuste `hedge_min_probability`, `exposure_alert_min_probability` e `cost_warning_min_probability` em `FinanceConfig`, ou `opportunity_min_probability` e `downside_min_probability` em `AgroConfig`. O `ugear run` usa os padrões; para mudá-los, monte o pipeline em Python e passe a configuração aos estágios:

```python
from universal_gear.plugins.finance.config import FinanceConfig

config = FinanceConfig(hedge_min_probability=0.09)
```

**Lendo o scorecard.** Uma decisão tomada a 15% deve ver o seu movimento em cerca de um caso a cada sete. Julgue as decisões pela calibração (os movimentos vieram mais ou menos com a frequência da probabilidade informada), não por quantas vezes cada uma "acertou".

---

## 7. Gerando a Estrutura de um Novo Plugin

A maneira mais rápida de criar um novo plugin é com o scaffold da CLI:

```
ugear new-plugin energy
```

Isso gera nove arquivos seguindo todas as convenções do projeto: configuração, seis implementações de estágio e um esqueleto de testes. Após preencher os TODOs, valide com:

```
ugear check-plugin energy
```

Para um passo a passo detalhado, consulte [tutorial-first-plugin.pt-BR.md](tutorial-first-plugin.pt-BR.md).

---

## 8. Listando Plugins Registrados

O Universal Gear disponibiliza um comando CLI para inspecionar quais plugins estão registrados e disponíveis no seu ambiente.

Listar todos os plugins registrados em todos os estágios:

```
ugear plugins
```

Listar plugins registrados para um estágio específico:

```
ugear plugins collector
ugear plugins processor
ugear plugins analyzer
ugear plugins model
ugear plugins action
ugear plugins monitor
```

O comando importa só os módulos dos plugins integrados, então um plugin de outro pacote, ou um criado com `ugear new-plugin`, não aparece nele.
