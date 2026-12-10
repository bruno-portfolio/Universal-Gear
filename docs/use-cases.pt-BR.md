# Casos de Uso -- Para quem é o Universal Gear?

*[Read in English](use-cases.md)*

O Universal Gear é um framework de decisão, não um painel de controle. Ele não apenas mostra dados -- ele diz o que os dados significam, o que pode acontecer em seguida e o que você deveria considerar fazer a respeito. Este guia mostra como diferentes profissionais podem usá-lo hoje, sem escrever uma única linha de código.

---

## 1. O Analista de Commodities

**Cenário**: Você acompanha preços de soja, milho ou café semanalmente e precisa decidir quando comprar, vender ou fazer hedge.

**Sem o Universal Gear**: Você consulta o site da CEPEA, copia os números para o Excel, observa a tendência a olho nu e segue a intuição. Se alguém pergunta por que você tomou aquela decisão, você dá de ombros.

**Com o Universal Gear**:

```bash
ugear run agro
```

A ferramenta busca dados reais de preços da CEPEA, comprime o ruído diário em padrões semanais, detecta tendências, projeta cenários e produz recomendações concretas -- tudo em um único comando. `ugear run agro --sample` roda o mesmo pipeline offline com os dados de amostra inclusos (90 preços diários de soja, de julho ao início de novembro de 2024), e a saída fica assim:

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

O que cada linha significa:

- **90 eventos com confiabilidade 0.85** -- todos os registros da amostra passaram na validação. O 0.85 é uma pontuação fixa dada à amostra inclusa; uma execução ao vivo pontua a fração dos registros da CEPEA que passaram. Uma pontuação de confiabilidade abaixo de 0.10 interromperia o pipeline inteiramente.
- **18 estados semanais** -- a ferramenta comprimiu o ruído diário de preços em padrões semanais. Em vez de ficar olhando para 90 pontos de dados individuais, você agora tem 18 períodos limpos e comparáveis.
- **1 hipótese** -- nesta amostra o preço não mostra desvio em relação à média recente nem tendência persistente, então a hipótese é que ele fica dentro da faixa normal; a confiança de 44% é a frequência com que o preço ficou a até 1.5 desvios-padrão da média dos preços anteriores (7 de 16 semanas). Com outros dados ela pode ser uma tendência de preço ou um desvio em relação à média recente. Esta é uma afirmação testável, não um palpite -- ela vem com critérios de validação e de falsificação.
- **27 cenários** -- o sistema projetou o que pode acontecer em seguida, combinando premissas de taxa de câmbio (BRL/USD), estimativas de produtividade da safra e níveis de prêmio de exportação. Cada cenário tem uma probabilidade, um intervalo de confiança e um nível de risco. As probabilidades e os intervalos são medidos a partir das 16 variações de duas semanas dos 18 preços semanais; com menos de 10 semanas de histórico o plugin emite um relatório "Not enough history" em vez de decidir.
- **1 decisão** -- nenhum grupo de cenários que se movem na mesma direção chega à probabilidade mínima do seu tipo de decisão: além da margem de 5%, os cenários somam cerca de 2% para cima e 8% para baixo, contra um mínimo de 15% de cada lado. Então a recomendação é manter a posição e seguir monitorando, com confiança de 90%, a probabilidade de nenhum desses movimentos acontecer. Quando um grupo chega a ela, cada decisão cita o seu cenário, o preço projetado contra o baseline e a probabilidade somada do movimento, e inclui o custo de estar errado nas duas direções.
- **1 scorecard** -- um por decisão, marcado como pendente: o monitor agro ainda não tem o resultado observado, então não pontua as decisões. Quando houver valores observados (por exemplo, pelo `actuals` do monitor de backtest), a etapa de feedback informa taxa de acerto, erro absoluto médio e viés com sinal.

**Para o seu painel de BI**: Exporte o resultado completo como JSON estruturado para importar no Excel, Power BI ou qualquer outra ferramenta:

```bash
ugear run agro --output json > agro_decisions.json
```

---

## 2. O Analista Financeiro / Macroeconômico

**Cenário**: Você monitora USD/BRL, SELIC, inflação e ativos ligados a commodities. Você precisa sinalizar riscos para a sua equipe antes da reunião de segunda-feira.

**Sem o Universal Gear**: Você consulta o site do Banco Central, varre o Bloomberg, monta uma apresentação manualmente e torce para não ter perdido um sinal escondido no meio do ruído.

**Com o Universal Gear**:

```bash
ugear run finance
```

O pipeline `finance` aplica a mesma lógica de seis etapas a dados macroeconômicos:

- **Observation** -- Coleta a taxa de câmbio USD/BRL (PTAX) e a meta da SELIC do BCB; a inflação pelo IPCA pode ser adicionada em `FinanceConfig.indicators`.
- **Compression** -- Normaliza indicadores heterogêneos em janelas de tempo comparáveis.
- **Hypothesis** -- Detecta anomalias como "USD/BRL rate 2.3 std devs above recent mean" (a cotação semanal mais recente contra a média e o desvio-padrão de todas as semanas anteriores da janela), três valores semanais seguidos que só sobem ou só caem e picos de volatilidade do USD/BRL, e as enquadra como afirmações testáveis; quando nada disso aparece, afirma que o USD/BRL está dentro da faixa normal.
- **Simulation** -- Projeta 15 cenários combinando cinco níveis de USD/BRL (de -12.5% a +12.5% em torno da cotação observada) com três níveis de SELIC (-1, 0 e +1 ponto percentual em torno da meta observada). Cada cenário recebe uma probabilidade, medida pelas variações de duas semanas da janela, e um nível de risco dado pelo tamanho do seu movimento de câmbio.
- **Decision** -- Emite quatro tipos de decisão, cada uma com uma pontuação de confiança e uma estimativa de custo do erro: recomendação de hedge (`recommendation`: proteger custos em BRL contra a alta do USD) quando os cenários com USD/BRL mais de 5% acima do baseline somam a probabilidade mínima desse tipo; alerta de exposição (`alert`: revisar recebíveis em USD e preços de exportação) quando os cenários mais de 5% abaixo a somam; aviso de impacto de custo (`trigger`: revisar orçamentos de importação e contratos com fornecedores) quando a somam os cenários de risco alto (USD/BRL mais de 10% longe do baseline) que movem em 5% ou mais um índice de custo composto (60% câmbio, 40% SELIC); e, fora isso, um relatório (`report`): sem sinal acionável, ou histórico curto demais (menos de 10 semanas) para medir os movimentos.
- **Feedback** -- Mantém cada decisão pendente até o resultado observado estar disponível e verifica se a fonte do BCB mudou.

O formato de saída é idêntico ao do pipeline agro. O mesmo painel Rich, as mesmas seis etapas, a mesma exportação em JSON. Se você já sabe ler a saída do agro, sabe ler a saída do finance.

> **Nota**: O pipeline `finance` está totalmente implementado com dados do BCB (Banco Central do Brasil). Execute `ugear run finance` para experimentá-lo, ou `ugear run finance --sample` para rodá-lo offline com uma cópia de dados do BCB inclusa no pacote.

---

## 3. O Analista de Business Intelligence

**Cenário**: Você constrói painéis no Power BI ou Tableau. Seu chefe pergunta "e o que esses dados significam?" e você percebe que seu painel mostra **o que aconteceu**, mas não **o que fazer a respeito**.

**O problema**: Ferramentas tradicionais de BI são descritivas. Elas visualizam dados históricos. Elas não geram hipóteses, projetam cenários nem recomendam ações. Essa camada de raciocínio geralmente é feita de forma improvisada na cabeça de alguém -- sem documentação e sem possibilidade de reprodução.

**Com o Universal Gear**: O Universal Gear é a camada de raciocínio entre a sua fonte de dados e o seu painel. Ele pega observações brutas, passa por um pipeline analítico estruturado e produz decisões legíveis por máquina que o seu painel pode exibir junto com as métricas brutas.

Veja um fluxo de trabalho na prática:

```bash
# Executa o pipeline e exporta JSON estruturado
ugear run agro --output json > decisions.json

# Importe decisions.json no Power BI como fonte de dados
```

A saída em JSON contém o resultado de cada etapa: eventos brutos, estados comprimidos, hipóteses com pontuações de confiança, cenários simulados com probabilidades e decisões com níveis de risco e estimativas de custo do erro. Seu painel agora pode mostrar:

- Um gráfico de tendência (da etapa de compressão)
- Hipóteses ativas e seus níveis de confiança (da etapa de hipótese)
- Uma tabela comparativa de cenários com probabilidades (da etapa de simulação)
- Ações recomendadas com indicadores de risco (da etapa de decisão)
- Um rastreador de precisão histórica (da etapa de feedback)

**Execução agendada**: Execute o Universal Gear como um cron job ou tarefa agendada. Cada execução produz um arquivo JSON novo. Aponte seu painel para o diretório de saída, e ele se atualiza automaticamente com novas hipóteses e recomendações a cada ciclo.

```bash
# Exemplo: executar toda segunda-feira às 7:00 da manhã
0 7 * * 1  ugear run agro --output json > /data/agro_latest.json
```

O esquema JSON completo de cada etapa está documentado em [contracts.pt-BR.md](contracts.pt-BR.md).

---

## 4. O Desenvolvedor / Engenheiro de Dados

**Cenário**: Você quer construir um pipeline de decisão personalizado para o seu domínio -- logística, precificação de energia, gestão de estoque ou qualquer outra área onde raciocínio estruturado sobre dados ruidosos seria útil.

**O Universal Gear oferece**: Um pipeline tipado, validado e com seis etapas, com contratos entre cada uma delas. Você implementa a lógica do domínio; o framework cuida da orquestração, validação, observabilidade e feedback.

O sistema de plugins segue um padrão simples. Veja um coletor:

```python
from universal_gear.core.contracts import CollectionResult
from universal_gear.core.interfaces import BaseCollector
from universal_gear.core.registry import register_collector

@register_collector("my_domain")
class MyCollector(BaseCollector[MyConfig]):
    async def collect(self) -> CollectionResult:
        ...
```

Cada etapa tem a mesma estrutura: uma classe base, um decorator de registro, uma entrada tipada e uma saída tipada. Os seis decorators são `register_collector`, `register_processor`, `register_analyzer`, `register_model`, `register_action` e `register_monitor`.

Plugins externos podem ficar em um pacote separado: importar o módulo deles os registra, e suas classes vão direto para o `Pipeline` -- sem necessidade de alterações no Universal Gear. A descoberta via entry points não está implementada.

Para um passo a passo completo, veja [plugins.pt-BR.md](plugins.pt-BR.md). Para os contratos de dados entre etapas, veja [contracts.pt-BR.md](contracts.pt-BR.md). Para instalação e primeira execução, veja [quickstart.pt-BR.md](quickstart.pt-BR.md).

---

## 5. O Não-Programador

**Cenário**: Você toma decisões recorrentes no trabalho -- comprar suprimentos, definir preços, escolher fornecedores -- mas não escreve código. Você quer uma forma estruturada de pensar sobre decisões em vez de seguir a intuição.

**Com o Universal Gear**: Peça a alguém técnico para executar o pipeline e exportar os resultados como planilha:

```bash
ugear run agro --sample --output xlsx
```

Isso cria um arquivo `.xlsx` com sete abas -- uma por etapa do pipeline mais um dashboard. Abra-o no Excel ou no Google Sheets. Cada aba de etapa começa com uma linha de instrução que a descreve e uma linha de cabeçalhos de coluna, seguidas dos resultados do pipeline para aquela etapa, um por linha. A aba DASHBOARD resume a execução: total de decisões e decisões acionáveis, taxa de acerto e erro percentual absoluto médio das previsões conferidas (N/A enquanto todas as decisões aguardam o resultado observado), número de fontes degradadas, duração total e status do pipeline.

Você não precisa preencher nada. O pipeline já executou, coletou dados, detectou tendências, projetou cenários e gerou recomendações. Seu trabalho é revisar a aba de decisões, comparar os cenários e agir com base nos alertas.

Sem programação, sem APIs. Abra a planilha gerada e explore os resultados.

---

## 6. Futuro: O Analista de Saúde

**Cenário**: Você trabalha com monitoramento epidemiológico ou planejamento de capacidade hospitalar. Você precisa detectar surtos precocemente, projetar ocupação de leitos e recomendar alocação de recursos -- com base em dados, não em intuição.

**Como funcionaria**: O pipeline do Universal Gear é agnóstico em relação ao domínio. As mesmas seis etapas que analisam preços de soja podem analisar dados epidemiológicos:

- **Observation** -- Um coletor `saude` busca dados de notificação do DATASUS ou de APIs de secretarias estaduais de saúde.
- **Compression** -- Normaliza contagens de casos por semana epidemiológica e região, ajustando para atrasos de notificação.
- **Hypothesis** -- Detecta anomalias: "Notificações de dengue em Minas Gerais estão 2.8 desvios padrão acima da média sazonal de 5 anos."
- **Simulation** -- Projeta cenários: "Se a trajetória atual se mantiver, a capacidade hospitalar em Belo Horizonte atinge 90% em 3 semanas."
- **Decision** -- Emite alertas: "Considere ativar leitos de contingência na região metropolitana. Confiança: 0.74. Nível de risco: alto."
- **Feedback** -- Avalia se os alertas de surto do ciclo anterior se concretizaram, atualiza a linha de base e ajusta os limiares de detecção.

**Este plugin ainda não existe** -- mas a arquitetura está pronta para ele. Os contratos, as comportas de validação e o ciclo de feedback já estão implementados. Um plugin `saude` precisaria implementar seis classes (uma por etapa) seguindo o mesmo padrão do plugin `agro` existente.

Quer construí-lo? Comece por [plugins.pt-BR.md](plugins.pt-BR.md).

---

## Referência Rápida

| Perfil | Comando | O que você obtém |
|---|---|---|
| Analista de Commodities | `ugear run agro` | Hipóteses de tendência de preço, recomendações de venda futura, alertas de risco |
| Analista Financeiro | `ugear run finance` | Cenários de câmbio e trajetória de juros, alertas de hedge |
| Analista de BI | `ugear run agro --output json` | JSON estruturado para integração com painéis |
| Não-Programador | `ugear run <pipeline> --output xlsx` | Resultados do pipeline exportados como relatório xlsx de 7 abas |
| Desenvolvedor | `pip install -e ".[dev]"` | SDK completo de plugins, contratos tipados, suíte de testes |
| Analista de Saúde | `ugear run saude` | Detecção de surtos, projeções de capacidade (futuro) |

---

## Próximos Passos

- [quickstart.pt-BR.md](quickstart.pt-BR.md) -- Instale o Universal Gear e execute seu primeiro pipeline em menos de cinco minutos.
- [cli.pt-BR.md](cli.pt-BR.md) -- Referência completa da CLI com todos os comandos e opções.
- [architecture.pt-BR.md](architecture.pt-BR.md) -- Como o pipeline de seis etapas funciona por dentro.
- [contracts.pt-BR.md](contracts.pt-BR.md) -- Referência completa de esquemas para entrada e saída de cada etapa.
- [plugins.pt-BR.md](plugins.pt-BR.md) -- Construa e distribua seu próprio plugin de domínio.
