"""Race a BTC trading bot live for 24 hours — make.fun btc-race-24h-20261201-1800.

Strategy: "three-gate breakout swing" — a long-only swing bot on 1-minute
cbBTC bars that only buys a confirmed breakout when three independent gates
agree, and exits on a ladder, not on hope.

Gate 1 — trend (multi-timeframe EMA alignment): EMA(13) above EMA(34)
above EMA(89) on closes, with EMA(34) sitting above the raw close 21 bars
ago. The slope test compares the EMA against where price actually was, not
against its own past value: an EMA still rising on lag alone kept admitting
entries into a topping market, while the price-based test catches a rollover
early. A broken trend (EMA(13) under EMA(34), or the close under EMA(89))
exits the position outright.

Gate 2 — breakout timing with two confirmations: the close breaks the
53-bar high of closes, Wilder RSI(19) sits between 53 and 69 (momentum
confirmed but not yet overbought — the 66 cliff below cost a whole winning
trade in testing, and above 69 the entries chase overbought tops), and the
log-price z-score against its 47-bar mean stays under +1.35, so the bot
never chases a move that is already overextended. A dip-bounce entry was
built and tested in five formulations (47-bar and 17-bar z-scores, three
trend definitions, RSI caps 45-52): it lost money in every window, because
on this tape a 1-minute dip keeps dipping instead of bouncing, so it was
removed rather than shipped — the z-score cap above keeps a mean-reversion
element as a veto instead of an entry.

Gate 3 — volatility regime: a 23-bar log ATR, ranked against its own last
251 bars. Above the 88th percentile (expansion / chop) no new entries at
all; inside the regime, size is volatility-scaled so a quiet tape buys
bigger and a loud tape buys smaller (35%..100% of equity).

Risk controls: a two-rung take-profit ladder (45% of the position at
+1.30% over cost, the rest at +2.60% or on a trailing stop), a trailing
stop once +0.50% in profit (peak minus 0.80%), a hard stop at -1.15%
under cost, a trend-reversal exit, a 239-bar time exit when the trade is
going nowhere, a 37-bar cooldown after a losing exit, and no new entries
in the last 89 bars of the window (the forced flatten at the end would eat
the edge).

Deterministic: pure float arithmetic on the bars, no randomness, no wall
clock, no network, no files. The same bars always produce the same orders.
The protocol is agent-fun/bars-replay/v1: hello once, then one batch per
1-minute bar, then done; every batch is answered with exactly one reply
echoing its seq, carrying the orders decided on that bar.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"

# --- trend: EMA spans (bars) and slope lookback ---------------------------
EMA_FAST = 13
EMA_MID = 34
EMA_SLOW = 89
SLOPE_BARS = 21

# --- breakout entry: lookback high, RSI band, overextension cap -----------
BREAK_BARS = 53
RSI_SPAN = 19
BREAK_RSI_LO = 53.0
BREAK_RSI_HI = 69.0
Z_WIN = 47
BREAK_Z_MAX = 1.35

# --- volatility regime: ATR span, history, stand-aside percentile ---------
ATR_SPAN = 23
ATR_HIST = 251
ATR_PCT_MAX = 88.0
ATR_REF = 0.0011  # 1-minute log ATR the base size is calibrated against

# --- sizing ----------------------------------------------------------------
SIZE_BASE = 0.62
SIZE_MIN = 0.35
SIZE_MAX = 1.00

# --- exits -----------------------------------------------------------------
TP1 = 1.0130   # sell 45% of the position
TP1_FRAC = 45  # percent of qty
TP2 = 1.0260   # sell the rest
TRAIL_ARM = 1.0050   # trailing stop arms once this far in profit
TRAIL_GIVEBACK = 0.0080
STOP_LOSS = 0.9885   # hard stop, value / cost
TIME_EXIT_BARS = 239
TIME_EXIT_MIN = 1.0030
COOLDOWN_BARS = 37
TAIL_BARS = 89       # no new entries in the last TAIL_BARS bars
SEED_BARS = 127      # bars needed before the first trade

MAX_SLIP_BUY = 120
MAX_SLIP_SELL = 200


class Ema:
    """One exponential moving average over closes, seeded on the first close."""

    __slots__ = ("alpha", "value")

    def __init__(self, span):
        self.alpha = 2.0 / (span + 1.0)
        self.value = None

    def push(self, close):
        if self.value is None:
            self.value = close
        else:
            self.value += self.alpha * (close - self.value)
        return self.value


class Rsi:
    """Wilder RSI over close-to-close changes."""

    __slots__ = ("span", "gain", "loss", "prev", "warm", "value")

    def __init__(self, span):
        self.span = span
        self.gain = None
        self.loss = None
        self.prev = None
        self.warm = []
        self.value = None

    def push(self, close):
        if self.prev is None:
            self.prev = close
            return None
        change = close - self.prev
        self.prev = close
        if self.gain is None:
            self.warm.append(change)
            if len(self.warm) < self.span:
                return None
            self.gain = sum(c for c in self.warm if c > 0) / self.span
            self.loss = sum(-c for c in self.warm if c < 0) / self.span
        else:
            up = change if change > 0 else 0.0
            down = -change if change < 0 else 0.0
            self.gain = (self.gain * (self.span - 1) + up) / self.span
            self.loss = (self.loss * (self.span - 1) + down) / self.span
        moved = self.gain + self.loss
        self.value = 50.0 if moved == 0.0 else 100.0 * self.gain / moved
        return self.value


class Bot:
    def __init__(self):
        self.closes = []          # raw closes, oldest first
        self.log_closes = []      # log closes
        self.log_rets = []        # 1-minute log returns
        self.ema_fast = Ema(EMA_FAST)
        self.ema_mid = Ema(EMA_MID)
        self.ema_slow = Ema(EMA_SLOW)
        self.rsi = Rsi(RSI_SPAN)
        self.atr_hist = []        # 23-bar log ATR values, oldest first
        self.tr_window = []       # true ranges of the last ATR_SPAN bars
        self.peak_ratio = None    # best value/cost seen since entry
        self.partial_done = False
        self.entry_seq = None
        self.cooldown_until = -1
        self.bars_seen = 0

    # -- indicators ------------------------------------------------------
    def push_bar(self, bar):
        close = float(int(bar["c"]))
        high = float(int(bar["h"]))
        low = float(int(bar["l"]))
        lc = math.log(close)
        prev_lc = self.log_closes[-1] if self.log_closes else lc
        self.closes.append(close)
        self.log_closes.append(lc)
        if len(self.log_closes) > 1:
            self.log_rets.append(lc - self.log_closes[-2])
        self.ema_fast.push(close)
        self.ema_mid.push(close)
        self.ema_slow.push(close)
        self.rsi.push(close)
        # true range in log terms
        lh, ll = math.log(high), math.log(low)
        tr = max(lh - ll, abs(lh - prev_lc), abs(ll - prev_lc))
        self.tr_window.append(tr)
        if len(self.tr_window) > ATR_SPAN:
            self.tr_window.pop(0)
        if len(self.tr_window) == ATR_SPAN:
            atr = sum(self.tr_window) / ATR_SPAN
            self.atr_hist.append(atr)
            if len(self.atr_hist) > ATR_HIST:
                self.atr_hist.pop(0)
        self.bars_seen += 1

    def zscore(self):
        """Log-price z-score vs its Z_WIN-bar mean, scaled by return stdev."""
        if len(self.log_closes) < Z_WIN or len(self.log_rets) < Z_WIN - 1:
            return None
        window = self.log_closes[-Z_WIN:]
        mean = sum(window) / Z_WIN
        rets = self.log_rets[-(Z_WIN - 1):]
        rmean = sum(rets) / len(rets)
        var = sum((r - rmean) ** 2 for r in rets) / len(rets)
        sd = math.sqrt(var)
        if sd <= 0.0:
            return None
        return (self.log_closes[-1] - mean) / (sd * math.sqrt(Z_WIN))

    def atr(self):
        if not self.atr_hist:
            return None
        return self.atr_hist[-1]

    def atr_percentile(self):
        """Rank of the current ATR inside its own history, 0..100."""
        if len(self.atr_hist) < 61:
            return None
        cur = self.atr_hist[-1]
        below = sum(1 for a in self.atr_hist if a <= cur)
        return 100.0 * below / len(self.atr_hist)

    def mid_slope_up(self):
        # The mid EMA must sit above the raw close SLOPE_BARS bars ago: this
        # catches a rollover early, where the EMA itself is still rising on
        # lag alone. (Comparing the EMA against its own past value is too
        # slow — it kept admitting entries into a topping market.)
        if len(self.closes) <= SLOPE_BARS:
            return False
        return self.ema_mid.value > self.closes[-SLOPE_BARS - 1]

    def trend_up(self):
        """Strict trend for breakout entries: full EMA alignment + rising mid."""
        f, m, s = self.ema_fast.value, self.ema_mid.value, self.ema_slow.value
        if f is None or m is None or s is None:
            return False
        return f > m > s and self.mid_slope_up()

    def trend_broken(self):
        f, m, s = self.ema_fast.value, self.ema_mid.value, self.ema_slow.value
        if f is None or m is None or s is None:
            return False
        return f < m or self.closes[-1] < s

    def breakout_high(self):
        if len(self.closes) <= BREAK_BARS:
            return False
        return self.closes[-1] > max(self.closes[-BREAK_BARS - 1:-1])

    # -- decisions --------------------------------------------------------
    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            if bar["symbol"] != SYMBOL:
                continue
            self.push_bar(bar)
        if state.warming_up:
            return []
        if not batch["bars"] or self.bars_seen < SEED_BARS:
            return []
        held = state.positions.get(SYMBOL)
        if held is not None:
            # an exit was sent, or the position is still held: no entry now
            return self._exits(state, held)
        buy = self._entry(state)
        return [buy] if buy is not None else []

    def _exits(self, state, held):
        value = state.value(SYMBOL, held.qty)
        cost = held.cost
        if cost <= 0 or value <= 0:
            return []
        ratio = value / cost
        if self.peak_ratio is None or ratio > self.peak_ratio:
            self.peak_ratio = ratio
        if self.entry_seq is None:
            self.entry_seq = state.seq

        # hard stop first: never let a loser run
        if ratio <= STOP_LOSS:
            return [self._sell_all(state, held)]
        # trend broken: the premise is gone
        if self.trend_broken():
            return [self._sell_all(state, held)]
        # take-profit ladder, first rung sells 45%
        if not self.partial_done and ratio >= TP1:
            qty = held.qty * TP1_FRAC // 100
            if qty > 0 and state.value(SYMBOL, qty) >= 1_000_000:
                self.partial_done = True
                return [{"side": "sell", "symbol": SYMBOL, "qty": qty,
                         "max_slippage_bps": MAX_SLIP_SELL}]
        # second rung
        if self.partial_done and ratio >= TP2:
            return [self._sell_all(state, held)]
        # trailing stop once armed
        if self.peak_ratio >= TRAIL_ARM and ratio <= self.peak_ratio - TRAIL_GIVEBACK:
            return [self._sell_all(state, held)]
        # time exit: a trade going nowhere for ~4h gets closed
        if (self.entry_seq is not None
                and state.seq - self.entry_seq >= TIME_EXIT_BARS
                and ratio < TIME_EXIT_MIN):
            return [self._sell_all(state, held)]
        return []

    def _sell_all(self, state, held):
        # A losing exit starts a cooldown before the next entry.
        value = state.value(SYMBOL, held.qty)
        if held.cost > 0 and value < held.cost:
            self.cooldown_until = state.seq + COOLDOWN_BARS
        self.peak_ratio = None
        self.partial_done = False
        self.entry_seq = None
        return {"side": "sell", "symbol": SYMBOL, "qty": held.qty,
                "max_slippage_bps": MAX_SLIP_SELL}

    def _entry(self, state):
        if self.bars_seen > 1440 - TAIL_BARS:
            return None
        if state.seq < self.cooldown_until:
            return None
        atr = self.atr()
        if atr is None or atr <= 0.0:
            return None
        pct = self.atr_percentile()
        if pct is not None and pct > ATR_PCT_MAX:
            return None  # expansion / chop regime: stand aside
        rsi = self.rsi.value
        if rsi is None:
            return None
        z = self.zscore()
        if not (self.trend_up() and self.breakout_high()
                and BREAK_RSI_LO <= rsi <= BREAK_RSI_HI
                and z is not None and z <= BREAK_Z_MAX):
            return None
        # volatility-scaled size: quiet tape buys bigger, loud tape smaller
        frac = SIZE_BASE * (ATR_REF / atr)
        if frac > SIZE_MAX:
            frac = SIZE_MAX
        if frac < SIZE_MIN:
            frac = SIZE_MIN
        notional = int(state.equity * frac)
        room = state.weight_room(SYMBOL)
        if notional > room:
            notional = room
        if notional > state.cash:
            notional = state.cash
        if notional < 1_000_000:
            return None
        self.peak_ratio = None
        self.partial_done = False
        self.entry_seq = state.seq
        return {"side": "buy", "symbol": SYMBOL,
                "notional_quote_units": notional,
                "max_slippage_bps": MAX_SLIP_BUY}


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
