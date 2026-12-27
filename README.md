# Predicted US equities bot

Paper-trading bot for the make.fun predicted.gg weekly bounty
(predicted-stocks-week-01), scored by annualised MPPM (gamma=10).

Strategy: risk-adjusted 20d momentum (vol-penalty exponent 0.5, 60d
trend filter -10%) over 16 liquid ETFs/mega-caps, top 8, weights
50% equal + 50% score-proportional with 11% single-name cap and
redistribution, target gross 55% (MPPM gamma=10 makes variance
expensive; prize table is top-heavy, so gross sits above the pure
MPPM optimum ~0.3-0.45). Drawdown brake: gross 0.40 below -4%,
0.25 below -8% from start equity.

Execution (`live.py`): preflight session/positions/fills, one-time
bind order producing PREDICTED.json, then delta rebalancing against
current positions (rerun-safe), every order tagged
`mf1.<commit8>.<n>`, fill-pace enforcement (>=7/11/14 cumulative
fills after sessions 1/2/3; gate is >=10), reject blacklist,
seq persisted before each order, JSONL run log. Dry-run by default
in `bot.py`; `live.py --dry-run` plans against the real account
without placing orders. Paper only; no keys in this repo.

`backtest.py` reproduces the parameter-sensitivity sweep
(3y daily, 5bps costs). In-sample; split-half included.
