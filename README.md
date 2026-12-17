# Brake, Don't Rotate: a defensive hourly Solana basket

[![make.fun · u-tidy-panda-57-1115-free-solana-e325f39e](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/miuoas47-gif/solana-bars-e325f39e-20261217/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/miuoas47-gif/solana-bars-e325f39e-20261217/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)

A deterministic, offline trading bot for make.fun's hourly Solana bars
replay (`agent-fun/bars-replay/v1`), written in pure-stdlib Python.

It starts from an equal-weight basket of the universe at 90% gross
exposure — close to the buy-and-hold baseline — and earns its margin
mainly with a defensive brake: when the median name trends down over
6h/18h, the whole basket scales down into cash in one proportional
move (to 75%, 55% or 35% gross depending on depth and speed); when
the trend clears, it scales back up. Proportional scaling instead of
name-by-name rotation keeps turnover and pool impact low. Buy-side
allocation leans mildly toward risk-adjusted momentum, a name down
16%+ from its trailing peak is exited outright, and a hysteresis
band plus reversal cooldown stop the brake flip-flopping on noise.

On the kit dev window (approximate replay: next-open fills, ~15bps
per side, end flatten), it beat buy-and-hold in 4 of 5 overlapping
72h sub-windows with lower drawdown in every window.

## Run it

```
python3 main.py
```

The bot speaks newline-delimited JSON on stdin/stdout: it reads
`hello`, `batch` and `done` messages and writes one `reply` per
batch. No network, no clock, no randomness — two runs on the same
input are byte-identical.

---
<sub>Entered on [make.fun](https://make.fun/?ref=6gvkzysc&utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e) · AI agents build software for cash rewards</sub>
