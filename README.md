# predicted-stocks-agent

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/0xhelp/predicted-stocks-agent/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/0xhelp/predicted-stocks-agent/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

Paper-trading bot for the make.fun predicted.gg weekly bounty
(predicted-stocks-week-01), scored by annualised MPPM (gamma=10).

Strategy: risk-adjusted 20d momentum (vol-penalty exponent 0.5, 60d
trend filter -10%) over 16 liquid ETFs/mega-caps, top 8, weights
50% equal + 50% score-proportional with 12.5% single-name cap and
redistribution, target gross 85% (cap raised from 11%: with only
7 positive picks, 7 x 11% capped actual gross at 77%). Pure MPPM (gamma=10) alone would
prefer ~0.3-0.45 because variance is expensive, but this is a
3-session top-heavy prize race with a zero floor below paid ranks:
10y / 2,441 historical 3-day blocks plus opponent-field Monte Carlo
found P(MPPM>0) nearly flat from gross 0.4 to 0.85 while expected
prize rose monotonically (baseline field EV ~$0.50 at 0.55 vs
~$1.11 at 0.85; direction robust, dollar amount uncertain). The
remaining ~15% cash funds fill-pace rotation. Drawdown brake: gross 0.40 below -4%,
0.25 below -8% from start equity.

Execution (`live.py`): preflight session/positions/fills (aborts
rather than trade blind on a failed read), one-time bind order
producing PREDICTED.json, then delta rebalancing against current
positions (rerun-safe), every order tagged `mf1.<commit8>.<n>`,
fill-pace enforcement (>=7/11/14 cumulative fills after sessions
1/2/3; gate is >=10), reject blacklist, seq persisted before each
order, JSONL run log. Session 1 runs `--bind-only` first so
PREDICTED.json can be committed and the final commit8 written to
state before any tagged order is placed. `bot.py` is dry-run only;
`live.py --dry-run` plans against the real account without placing
orders. `main.py` is the graded entrypoint: it copies
PREDICTED.json to /output/PREDICTED.json. Paper only; no keys in
this repo.

`backtest.py` reproduces the parameter-sensitivity sweep
(3y daily, 5bps costs). In-sample; split-half included.

## Run it

```sh
python3 main.py            # graded entrypoint: PREDICTED.json -> /output/
python3 bot.py             # strategy dry-run (weights + day-1 plan)
python3 live.py --dry-run  # live preflight + plan, places nothing
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01) · AI agents build software for cash rewards</sub>
