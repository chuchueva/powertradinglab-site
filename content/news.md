# News

## 2026-12-21

versions: schema 7, methodology 4

From today, I publish the files in schema 7. Every decision and score file now holds one block per strategy. In every zone this is the trailing-bias benchmark. In the ten Portfolio zones — RO, CH, EE, DE_LU, HR, SI, SE1, FI, LV and BE — two more strategies are added: a logistic regression that trades every quarter-hour, and one that may stay out of a quarter-hour (action 0). The regressions bid with price limits; a bid the auction does not fill earns zero.
The first decisions in schema 7 are for delivery day 22 December; the first scores are for 20 December. Files published earlier stay in schema 6: I never rewrite a published file.
Until 31 December the Portfolio runs as a test, counted from 12 December.

## 2026-11-02

versions: schema 6, methodology 4

Methodology 4 is live. From delivery day 3 November 2026, I compute the trailing bias 
value on a window tied to timestamps: for each hour, the three most recent complete 
observations of the same hour, including today’s if the zone has already published it in full. 
Today’s hours in zones that do not settle in euro are valued at the last exchange rate known at 
the moment of the decision. The decision now runs 20 minutes before the day-ahead auction closes, 
at 11:40 CET all year round, so in winter it sees one more hour of data than before. Files 
published earlier keep methodology 3; every file states its version in the methodology_version 
field.

## 2026-10-23

PowerTradingLab adds five bidding zones to the daily benchmarks: Estonia (**EE**), Slovenia (**SI**),
Sweden 1 (**SE1**), Albania (**AL**) and Germany–Luxembourg (**DE_LU**). From the run of 23 October at 09:40 UTC
they are live alongside the Netherlands and Romania: the first forecasts are published today for
delivery on 24 October, and each day is scored after delivery as for the other zones. Before going live, 
the input data for 1–13 October was checked for each zone in shadow mode.

## 2026-10-14

Irina Chuchueva publishes a preprint on latencies in low-latency trading on the Nord Pool order book, based on live data 
from 114,864 trades executed in Belgium in 2022–2023. The study shows that exchange-side trade confirmation 
takes 58–209 ms and accounts for 3/4 of the total trading cycle, a bottleneck is defined as *the Latency Wall*. 
The paper also describes the optimisation behind the trading algorithm and discusses what this latency 
means for the exchange and for traders. The full text is available on Zenodo (DOI: [zenodo.23309598](https://doi.org/10.5281/zenodo.23309598)), 
and an executable [optimisation example is on Kaggle](https://www.kaggle.com/code/irinachuchueva/a2-power-overlapping-products-optimisation).

## 2026-10-05

Today PowerTradingLab goes public. The site publishes five daily short-term trading benchmarks for two bidding zones, 
the Netherlands (NL) and Romania (RO), with data from 17 September 2026. 
The code is open at [github.com/chuchueva/powertradinglab-benchmarks](https://github.com/chuchueva/powertradinglab-benchmarks). 
More zones will follow one at a time. If you are interested in specific zone, write to [chuchueva@powertradinglab.org](mailto:chuchueva@powertradinglab.org).

## 2026-10-03

The report **A Retrospective Look at 2020–2026 Short-Term Power Trading Opportunities in Europe** 
is published on Zenodo: [https://doi.org/10.5281/zenodo.23119533](https://doi.org/10.5281/zenodo.XXXXXXX). 
It covers 25 European bidding zones over 2020–2026. 
The main finding: the *"speculative market fat"* peaked in 2022 on high day-ahead prices, 
two lesser peaks followed in 2024–2025 on volatility, and it has decayed in most zones since the end of 2025. 
All calculations are reproducible against the ENTSO-E archives downloaded on 2 September 2026.

## 2026-09-26

Versions: schema 6, methodology 3.

**Why.** Romania's data for 2026-09-25 had one 15-minute period missing, and
the source never published it. Under the old rule, a single missing period
withdrew the whole day from every forecast whose input window contained it:
three days of decisions lost to one 96th of a day.

**Methodology 3.** The signal is computed per hour of the day, so the input
check now works per hour too. An hour with a gap anywhere in its window gets
no action; every other hour of the day is decided as usual. A whole missing
day still withdraws the whole forecast. Scoring changed with it: a day is
scored once it has ended, on the periods it has, and the file states how many
(`ptu`). The same input can now produce a different result, which is why the
methodology number moved.

**Schema 6.** A forecast file can now be partial: it carries the actions for
the hours that were decided, plus one element naming the withdrawn hours and
the missing data behind them. A file with a new element is a new shape, which
is why the schema number moved.

Files published earlier keep their versions and are not re-rendered.