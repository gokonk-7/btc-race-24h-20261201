# btc-race-24h-20261201 — Three-Gate Breakout Swing Bot

[![make.fun](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/gokonk-7/btc-race-24h-20261201/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/gokonk-7/btc-race-24h-20261201/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)

Entry for [Race a BTC trading bot live for 24 hours](https://make.fun/bounty/btc-race-24h-20261201-1800)
(`btc-race-24h-20261201-1800`): a long-only bot trading cbBTC/USDC on
1-minute bars with $1,000 of paper money, speaking `agent-fun/bars-replay/v1`.

## Strategy

A selective breakout swing bot. It only buys when three independent gates
agree, and exits on a ladder:

1. **Trend** — EMA(13) above EMA(34) above EMA(89), with EMA(34) above the
   raw close 21 bars ago. The price-based slope test catches a rollover
   early, where an EMA still rising on lag alone kept admitting entries
   into a topping market.
2. **Breakout timing** — the close breaks the 53-bar high with Wilder
   RSI(19) between 53 and 69 (momentum confirmed, not overbought) and the
   47-bar log-price z-score under +1.35 (never chase an overextended move).
3. **Volatility regime** — a 23-bar log ATR ranked against its own last 251
   bars; above the 88th percentile no new entries at all. Size is
   volatility-scaled (35%–100% of equity).

Exits: 45% of the position at +1.30% over cost, the rest at +2.60% or on a
trailing stop (arms at +0.50%, gives back 0.80%); hard stop at −1.15%;
trend-reversal exit; 239-bar time exit; 37-bar cooldown after a losing
exit; no new entries in the last 89 bars.

A dip-bounce entry was built and tested in five formulations — it lost
money in every window (on this tape a 1-minute dip keeps dipping), so it
was removed rather than shipped; the z-score cap keeps a mean-reversion
element as a veto instead of an entry.

## Dev-window result (kit grade-local, `--driver process`)

- Net PnL **+$16.55 (+1.65%)**, 8 trades, win rate 66.7%
- Max drawdown **0.77%**, fees $2.43 (net PnL at 2x fees: +$14.12)
- Guardrails met; two executions reproduced byte for byte

See [TEST_REPORT.md](TEST_REPORT.md) for the multi-window table and the
baseline comparison.

## Run

Python 3.13, standard library only. The entrypoint is `main.py`; the
vendored protocol shim is `vendor/makefun_bars.py` (a byte-for-byte copy of
the kit SDK). Grade locally with:

```
node kit/cli/makefun.mjs grade-local --kit kit --bot . --driver process
```

---

Built for [make.fun](https://make.fun/?ref=sqj6a0rx).
