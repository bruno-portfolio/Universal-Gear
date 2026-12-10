# Universal Gear -- Arquitetura

*[Read in English](architecture.md)*

Universal Gear é um framework de decisão open-source em Python para inteligência de mercado sob incerteza. Ele modela um pipeline de seis estágios que transforma observações brutas de mercado em decisões acionáveis e melhora continuamente por meio de um ciclo de feedback.

---

## Diagrama de Componentes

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

A seta tracejada de **Feedback** de volta para **Observation** representa o ciclo de feedback: os scorecards produzidos pelo estágio de monitoramento informam os ciclos de coleta subsequentes, permitindo que o pipeline se adapte ao longo do tempo.

---

## Decisões Arquiteturais

### DA-01: Nomenclatura do Pacote

| Aspecto | Valor                                      |
|---------|--------------------------------------------|
| Package | `universal_gear`                           |
| Repo    | `universal-gear`                           |
| Import  | `from universal_gear.core.pipeline import Pipeline` |
| CLI     | `ugear`                                    |

O pacote Python segue a convenção PEP 8 com underscores (`universal_gear`), enquanto o repositório utiliza a convenção kebab-case comum no GitHub (`universal-gear`). O ponto de entrada CLI é um alias curto (`ugear`) para uso ergonômico no terminal.

---

### DA-02: Sistema de Plugins -- Strategy Pattern + Registro por Decorador

Cada estágio do pipeline define uma interface abstrata (ABC). Implementações concretas são plugins registrados por nome.

**O registro** utiliza um decorador, que roda quando o módulo é importado:

```python
from universal_gear.core.contracts import CollectionResult
from universal_gear.core.interfaces import BaseCollector
from universal_gear.core.registry import register_collector

@register_collector("name")
class MyCollector(BaseCollector):
    async def collect(self) -> CollectionResult:
        ...
```

Esse padrão se aplica uniformemente a todos os seis tipos de estágio, um decorador para cada (`register_collector`, `register_processor`, `register_analyzer`, `register_model`, `register_action`, `register_monitor`). A descoberta de pacotes externos via entry points não está implementada: um plugin de terceiros se registra quando seu módulo é importado, e suas classes são passadas diretamente ao `Pipeline`, sem modificar o Universal Gear em si.

---

### DA-03: Orquestração do Pipeline

O objeto `Pipeline` recebe um plugin concreto por estágio. Ele passa a saída tipada de cada estágio como entrada para o próximo, validando os contratos entre estágios em tempo de execução.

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

Cada resultado de estágio é um modelo Pydantic que valida os próprios campos quando o estágio o constrói: uma confiança fora de [0, 1], uma hipótese sem critério de validação ou de falsificação ou uma simulação com menos de dois cenários é rejeitada. Entre estágios, `Pipeline._validate_transition` só levanta `StageTransitionError` quando `quality_report.reliability_score` fica abaixo de 0.1 ou quando compressão, hipótese ou decisão não produzem nenhum estado, hipótese ou decisão; ele não confere o tipo da saída de um estágio, então uma saída de outro tipo passa e só falha quando o pipeline ou o estágio seguinte lê um atributo que ela não tem, com um `AttributeError`.

---

### DA-04: Assíncrono por Padrão

Todas as interfaces de estágio são definidas como métodos `async def` por uniformidade, mesmo quando uma implementação específica é limitada por CPU.

- **Collectors** utilizam `async def collect()` com `httpx` como cliente HTTP padrão.
- **Todos os outros estágios** seguem a mesma convenção de assinatura `async def`.
- **O executor do pipeline** é invocado via `asyncio.run(pipeline.run())` no nível superior (ou aguardado diretamente quando já está dentro de um contexto assíncrono).

Essa decisão evita uma divisão entre APIs síncronas e assíncronas, mantém o modelo mental simples e permite que collectors e simuladores com uso intensivo de I/O sejam executados concorrentemente quando o pipeline suportar isso no futuro.

---

### DA-05: Observabilidade

A observabilidade estruturada é integrada desde o início, sem exigir dependências externas pesadas.

| Aspecto             | Implementação                                                                  |
|---------------------|--------------------------------------------------------------------------------|
| Logging estruturado | `structlog` -- saída JSON em produção, saída formatada em desenvolvimento      |
| Eventos de estágio  | Cada estágio emite eventos tipados: `stage.started`, `stage.completed`, `stage.failed` |
| Métricas internas   | Dataclass `StageMetrics` por execução (duração, flag de sucesso)               |
| Telemetria externa  | Sem dependência de Prometheus ou OpenTelemetry; a estrutura interna permite um adaptador futuro |

A dataclass `StageMetrics` captura dados de temporização e resultado para cada execução de estágio, tornando simples adicionar um adaptador de exportação (Prometheus, OpenTelemetry, Datadog) posteriormente sem alterar o código dos estágios.

---

### DA-06: Configuração

A configuração é tratada em dois níveis:

1. **Opções globais** -- flags de `ugear run` (`--verbose`, `--json`, `--fail-fast/--no-fail-fast`, `--output`). Não há objeto de configurações, nem leitura de variáveis de ambiente ou de arquivo `.env`.
2. **Configuração de plugin** -- Cada plugin define seu próprio `Config(BaseModel)` com campos e validação específicos do plugin.

Um formato declarativo `pipeline.yaml` está planejado para uma versão futura (pós-MVP) para permitir que pipelines sejam definidos sem escrever código Python.

```yaml
# Futuro -- não faz parte do MVP
pipeline:
  collector: rss
  processor: default
  analyzer: bayesian
  model: monte_carlo
  action: threshold
  monitor: basic
```

---

## Fluxo de Dados Entre Estágios

O pipeline é uma cadeia linear estrita com um ciclo de feedback. Cada estágio consome exatamente um resultado tipado e produz exatamente um resultado tipado.

```
 CollectionResult    CompressionResult   HypothesisResult   SimulationResult    DecisionResult     FeedbackResult
       |                   |                   |                  |                  |                  |
  [Observation] -----> [Compression] -----> [Hypothesis] -----> [Simulation] -----> [Decision] -----> [Feedback]
       ^                                                                                                 |
       |_________________________________________________________________________________________________|
                                              FeedbackResult (loop)
```

### Interfaces dos Estágios (ABCs)

| #  | Estágio      | ABC              | Método       | Entrada              | Saída                |
|----|------------- |------------------|--------------|----------------------|----------------------|
| 1  | Observation  | `BaseCollector`  | `collect()`  | --                   | `CollectionResult`   |
| 2  | Compression  | `BaseProcessor`  | `process()`  | `CollectionResult`   | `CompressionResult`  |
| 3  | Hypothesis   | `BaseAnalyzer`   | `analyze()`  | `CompressionResult`  | `HypothesisResult`   |
| 4  | Simulation   | `BaseSimulator`  | `simulate()` | `HypothesisResult`   | `SimulationResult`   |
| 5  | Decision     | `BaseDecider`    | `decide()`   | `SimulationResult`   | `DecisionResult`     |
| 6  | Feedback     | `BaseMonitor`    | `evaluate()` | `DecisionResult`     | `FeedbackResult`     |

### Detalhes dos Contratos

- **CollectionResult** -- Contém eventos brutos coletados de fontes de dados, além de um relatório de qualidade (completude, atualidade, confiabilidade da fonte).
- **CompressionResult** -- Uma lista de objetos `MarketState` que destilam os eventos brutos em uma representação estruturada e consultável.
- **HypothesisResult** -- Um conjunto de hipóteses testáveis derivadas dos estados de mercado comprimidos, cada uma com uma probabilidade a priori.
- **SimulationResult** -- Cenários simulados mais uma linha de base, quantificando a faixa de resultados possíveis para cada hipótese.
- **DecisionResult** -- Uma lista de instâncias de `DecisionObject`, cada uma representando uma recomendação de ação concreta com metadados de confiança e risco.
- **FeedbackResult** -- Scorecards que avaliam decisões passadas em relação aos resultados reais, realimentando o aprendizado no próximo ciclo de observação.
