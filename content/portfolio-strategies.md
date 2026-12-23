### Strategies

**Trailing bias**, the “simplest trading strategy”: how much of the market fat is repeatable. Imagine a trader with no model, only a habit. For each hour of the day the trader looks at the previous three days, sees whether buying or selling on the day-ahead auction paid better in that hour, and bids the same way for tomorrow. The profit of such a trader is `trailing_bias_value`.

**Logistic regression** uses the same three-day window. I train it with [train_logreg.py](https://github.com/chuchueva/powertradinglab-benchmarks/blob/main/models/train/train_logreg.py) and a fixed seed, so the training is reproducible. The model output lies between 0 and 1, and I use it in two variants:

1. **Always trades** (`logistic_regression_always_trades_value`): buy if the output is above 0.5, sell if it is below.
2. **Sensitive** (`logistic_regression_sens_value`): buy only if the output is above 0.5 + *s*, sell only if it is below 0.5 − *s*; in between there is no trade, because the model is not confident enough. The sensitivity *s* is 0.02 to 0.07, depending on the zone. This variant also applies day-ahead price limits: it buys only if the day-ahead price is below the buy limit and sells only if it is above the sell limit.
