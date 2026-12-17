#!/usr/bin/env python3
"""Deterministic hourly Solana bars strategy (agent-fun/bars-replay/v1).

Design: stay close to the equal-weight buy-and-hold baseline while the
market is calm or rising, and earn the margin over it mainly with a
defensive brake -- when the median name is trending down over 6h/18h,
scale the whole basket down into cash in one proportional move; when
the trend clears, scale back up. Proportional scaling (rather than
rotating name-by-name) keeps turnover and pool impact low, which
backtests on the kit dev window showed mattered more than stock
picking at hourly horizons. Two smaller tilts ride along: buy-side
allocation leans mildly toward risk-adjusted momentum, and a name in
freefall (down 16%+ from its trailing peak) is exited outright.
A hysteresis band plus a reversal cooldown stop the brake flip-flopping
on noise. Pure standard library, no clock, no randomness, no network:
two runs on the same input produce byte-identical replies.
"""

import json
import math
import sys

# --- tunables -------------------------------------------------------------
CHECK_EVERY = 6            # bars between brake checks
FIRST_CHECK = 6            # first brake check (needs a little history)
GROSS_BAND = 0.20          # ignore gross-exposure changes smaller than this
REVERSAL_COOLDOWN = 24     # bars before the brake may reverse direction
INITIAL_GROSS = 0.90       # starter basket: near fully invested
FULL_GROSS = 0.97          # gross exposure when no brake is applied
MAX_WEIGHT = 0.235         # per-name cap, safely under the 25% house cap
MAX_SLIPPAGE_BPS = 600     # generous: hourly gaps should not void orders
DISASTER_DROP = -0.16      # exit a name down this far from its trailing peak
TOPUP_BAR = 30             # spend leftover cash on the strongest names here
MIN_NOTIONAL_FALLBACK = 1_000_000  # $1 in micro-USDC if hello omits fees


def _f(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class Strategy:
    def __init__(self, hello):
        self.symbols = sorted(s["symbol"] for s in hello.get("symbols", []))
        self.price_scale = {s["symbol"]: int(s.get("price_scale", 0))
                            for s in hello.get("symbols", [])}
        self.qty_scale = {s["symbol"]: int(s.get("qty_scale", 0))
                          for s in hello.get("symbols", [])}
        caps = hello.get("caps", {}) or {}
        self.max_orders = int(caps.get("max_orders_per_bar", 16) or 16)
        self.max_weight_cap = _f(caps.get("max_weight_bps"), 2500) / 10000.0
        fees = hello.get("fees", {}) or {}
        self.min_notional = int(_f(fees.get("min_notional_quote_units"),
                                   MIN_NOTIONAL_FALLBACK))
        self.warmup = int(hello.get("warmup_bars", 0) or 0)
        self.history = {s: [] for s in self.symbols}   # closes, oldest first
        self.cash = 0
        self.equity = 0
        self.positions = {}                            # symbol -> qty (raw int)
        self.started = False
        self.topped_up = False
        self.order_seq = 0
        self.seq = 0
        self.last_change_seq = -10 ** 9
        self.last_change_dir = 0                       # -1 cut, +1 add

    # -- state -------------------------------------------------------------
    def apply_batch(self, batch):
        for bar in batch.get("bars", []) or []:
            sym = bar.get("symbol")
            if sym not in self.history:
                continue
            close = _f(bar.get("c")) / (10 ** self.price_scale.get(sym, 0))
            if close > 0:
                self.history[sym].append(close)
        account = batch.get("account", {}) or {}
        self.cash = int(_f(account.get("cash_quote_units")))
        self.equity = int(_f(account.get("equity_quote_units")))
        self.positions = {}
        for pos in account.get("positions", []) or []:
            qty = int(_f(pos.get("qty")))
            if qty > 0:
                self.positions[pos.get("symbol")] = qty

    def price(self, sym):
        hist = self.history.get(sym) or []
        return hist[-1] if hist else None

    def position_value(self, sym):
        qty = self.positions.get(sym, 0)
        price = self.price(sym)
        if not qty or price is None:
            return 0.0
        return qty / (10 ** self.qty_scale.get(sym, 0)) * price * 1_000_000.0

    def gross(self):
        if self.equity <= 0:
            return 0.0
        return sum(self.position_value(s) for s in self.symbols) / self.equity

    # -- signals -------------------------------------------------------------
    def momentum(self, sym, lookback):
        hist = self.history.get(sym) or []
        if len(hist) <= lookback or hist[-1 - lookback] <= 0:
            return None
        return hist[-1] / hist[-1 - lookback] - 1.0

    def market_trend(self, lookback):
        """Median momentum across the universe at one horizon."""
        vals = sorted(v for v in (self.momentum(s, lookback)
                                  for s in self.symbols) if v is not None)
        if not vals:
            return 0.0
        mid = len(vals) // 2
        return vals[mid] if len(vals) % 2 else 0.5 * (vals[mid - 1] + vals[mid])

    def target_gross(self):
        """The brake ladder: deeper/faster downtrend, less exposure."""
        slow = self.market_trend(18)
        fast = self.market_trend(6)
        if slow < -0.04 or fast < -0.025:
            return 0.35
        if slow < -0.02 or fast < -0.012:
            return 0.55
        if slow < -0.008 or fast < -0.005:
            return 0.75
        return FULL_GROSS

    def volatility(self, sym, lookback=24):
        hist = self.history.get(sym) or []
        rets = [math.log(hist[i] / hist[i - 1])
                for i in range(max(1, len(hist) - lookback), len(hist))
                if hist[i - 1] > 0 and hist[i] > 0]
        if len(rets) < 4:
            return 0.01
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return max(math.sqrt(var), 0.002)

    def score(self, sym):
        """Risk-adjusted momentum, used only to tilt buy allocation."""
        fast = self.momentum(sym, 6)
        slow = self.momentum(sym, 18)
        if fast is None and slow is None:
            return 0.0
        fast = 0.0 if fast is None else fast
        slow = fast if slow is None else slow
        return (0.55 * fast + 0.45 * slow) / (self.volatility(sym)
                                               * math.sqrt(12.0))

    def drawdown_from_peak(self, sym, lookback=36):
        hist = self.history.get(sym) or []
        if not hist:
            return 0.0
        peak = max(hist[-lookback:])
        return hist[-1] / peak - 1.0 if peak > 0 else 0.0

    # -- orders --------------------------------------------------------------
    def _client_id(self):
        self.order_seq += 1
        return "o%d" % self.order_seq

    def _buy(self, sym, notional):
        return {"side": "buy", "client_id": self._client_id(), "symbol": sym,
                "notional_quote_units": str(int(notional)),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def _sell(self, sym, qty):
        return {"side": "sell", "client_id": self._client_id(), "symbol": sym,
                "qty": str(int(qty)), "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def starter_orders(self):
        priced = [s for s in self.symbols if self.price(s) is not None]
        if not priced or self.cash <= 0 or self.equity <= 0:
            return []
        cap = min(MAX_WEIGHT, self.max_weight_cap * 0.96)
        slice_frac = min(INITIAL_GROSS / len(priced), cap)
        notional = int(min(slice_frac * self.equity,
                           self.cash * INITIAL_GROSS / len(priced)))
        if notional < self.min_notional:
            return []
        return [self._buy(s, notional) for s in priced[: self.max_orders]]

    def scale_orders(self, target):
        """Move gross exposure to `target`: proportional sells, or buys
        split by a mild momentum tilt under the per-name cap."""
        current = self.gross()
        delta = target - current
        if self.equity <= 0 or abs(delta) < GROSS_BAND:
            return []
        direction = 1 if delta > 0 else -1
        if (direction != self.last_change_dir
                and self.seq - self.last_change_seq < REVERSAL_COOLDOWN):
            return []
        orders = []
        if delta < 0:
            if current <= 0:
                return []
            frac = min(1.0, -delta / current)
            for sym in self.symbols:
                qty_held = self.positions.get(sym, 0)
                qty = int(qty_held * frac)
                if qty > 0:
                    orders.append(self._sell(sym, qty))
        else:
            budget = min(delta * self.equity, self.cash * 0.995)
            priced = [s for s in self.symbols if self.price(s) is not None]
            if budget < self.min_notional or not priced:
                return []
            tilts = {s: math.exp(max(-0.7, min(0.7, 0.30 * self.score(s))))
                     for s in priced}
            total = sum(tilts.values())
            cap = min(MAX_WEIGHT, self.max_weight_cap * 0.96)
            for sym in priced:
                room = cap * self.equity - self.position_value(sym)
                notional = int(min(budget * tilts[sym] / total, room))
                if notional >= max(self.min_notional,
                                   int(0.008 * self.equity)):
                    orders.append(self._buy(sym, notional))
        if orders:
            self.last_change_seq = self.seq
            self.last_change_dir = direction
        return orders[: self.max_orders]

    def disaster_orders(self):
        orders = []
        for sym in sorted(self.positions):
            if self.drawdown_from_peak(sym) <= DISASTER_DROP:
                orders.append(self._sell(sym, self.positions[sym]))
        return orders

    def topup_orders(self):
        """One mid-window spend of leftover cash on the two strongest
        names: keeps cash drag near zero and the trade count safely
        over the minimum even in a flat window."""
        if self.cash <= 0.015 * self.equity:
            return []
        ranked = [s for s in sorted(self.symbols,
                                    key=lambda s: -self.score(s))
                  if self.price(s) is not None]
        spend = int(self.cash * 0.45)
        if spend < self.min_notional or not ranked:
            return []
        return [self._buy(s, spend) for s in ranked[:2]]

    def on_batch(self, batch):
        seq = batch.get("seq")
        self.seq = seq if isinstance(seq, int) else 0
        self.apply_batch(batch)
        if self.seq < self.warmup:
            return []
        if not self.started:
            orders = self.starter_orders()
            if orders:
                self.started = True
            return orders
        disasters = self.disaster_orders()
        if disasters:
            return disasters
        rel = self.seq - self.warmup
        if rel >= TOPUP_BAR and not self.topped_up:
            self.topped_up = True
            orders = self.topup_orders()
            if orders:
                return orders
        if rel >= FIRST_CHECK and rel % CHECK_EVERY == 0:
            return self.scale_orders(self.target_gross())
        return []


def main():
    strategy = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        try:
            if kind == "hello":
                strategy = Strategy(msg)
            elif kind == "batch":
                seq = msg.get("seq")
                orders = []
                if strategy is not None:
                    try:
                        orders = strategy.on_batch(msg)
                    except Exception:
                        orders = []
                reply = {"type": "reply",
                          "seq": seq if isinstance(seq, int) else 0,
                          "orders": orders}
                out.write(json.dumps(reply, separators=(",", ":")) + "\n")
                out.flush()
            elif kind == "done":
                return 0
        except Exception:
            continue
    return 0


if __name__ == "__main__":
    sys.exit(main())
