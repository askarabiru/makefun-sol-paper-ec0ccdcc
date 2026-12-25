"""Hourly SOL/USDC paper trading bot (Dec 25), bars-replay/v1.

Deterministic cross-sectional momentum: every 4 bars rank symbols by a
volatility-penalised blend of 2/6/12/24-bar returns, hold the strongest
three above a minimum score with at most 60% of equity invested, keep
the rest in cash, and hard-stop any position down more than 4.5% from
cost. Stdlib only; no clock, randomness, or network.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

REBALANCE_EVERY = 4
MAX_HOLD = 3
EXPOSURE_BPS = 6000
MIN_SCORE = 0.0045
STOP_RATIO = 0.955
MIN_TRADE_BPS = 150
SLIPPAGE_BPS = 150

_history = {}


def momentum_score(closes):
    if len(closes) < 3 or closes[-1] <= 0:
        return None
    weighted = 0.0
    weight_sum = 0.0
    for lookback, weight in ((2, 0.25), (6, 0.30), (12, 0.25), (24, 0.20)):
        if len(closes) > lookback and closes[-1 - lookback] > 0:
            weighted += weight * (closes[-1] / closes[-1 - lookback] - 1.0)
            weight_sum += weight
    if not weight_sum:
        return None
    window = closes[-25:]
    moves = [abs(window[i] / window[i - 1] - 1.0)
             for i in range(1, len(window)) if window[i - 1] > 0]
    chop = sum(moves) / len(moves) if moves else 0.0
    return weighted / weight_sum - 0.35 * chop


def on_batch(state, batch):
    for bar in batch.get("bars", []):
        _history.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up or state.equity <= 0:
        return []

    orders = []
    stopped = set()
    for symbol, pos in dict(state.positions).items():
        value = state.value(symbol, pos.qty)
        if pos.cost > 0 and 0 < value < pos.cost * STOP_RATIO:
            orders.append({"side": "sell", "symbol": symbol, "qty": pos.qty,
                           "max_slippage_bps": SLIPPAGE_BPS})
            stopped.add(symbol)

    if (state.seq - state.warmup_bars) % REBALANCE_EVERY != 2:
        return orders

    ranked = []
    for symbol in state.symbols:
        score = momentum_score(_history.get(symbol, []))
        if score is not None and score > MIN_SCORE:
            ranked.append((score, symbol))
    ranked.sort(reverse=True)
    picks = ranked[:MAX_HOLD]

    cap_bps = state.hello["caps"]["max_weight_bps"]
    targets = {}
    if picks:
        total_strength = sum(score for score, _ in picks)
        for score, symbol in picks:
            targets[symbol] = min(int(EXPOSURE_BPS * score / total_strength),
                                  cap_bps - 100)

    min_trade = state.equity * MIN_TRADE_BPS // 10000
    for symbol, pos in dict(state.positions).items():
        if symbol in stopped:
            continue
        value = state.value(symbol, pos.qty)
        target_value = state.equity * targets.get(symbol, 0) // 10000
        if value > 0 and value - target_value > min_trade:
            if target_value == 0:
                qty = pos.qty
            else:
                qty = pos.qty * (value - target_value) // value
            if qty > 0:
                orders.append({"side": "sell", "symbol": symbol, "qty": qty,
                               "max_slippage_bps": SLIPPAGE_BPS})

    cash = state.cash
    for symbol, share_bps in targets.items():
        if symbol in stopped:
            continue
        held = state.positions.get(symbol)
        held_value = state.value(symbol, held.qty) if held else 0
        want = state.equity * share_bps // 10000 - held_value
        spend = min(want, state.weight_room(symbol), cash)
        if spend > min_trade:
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": spend,
                           "max_slippage_bps": SLIPPAGE_BPS})
            cash -= spend

    return orders[: state.hello["caps"]["max_orders_per_bar"]]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
