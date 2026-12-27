#!/usr/bin/env python3
"""predicted.gg US-equities race bot (paper only) — strategy + order planner.

Race: predicted-stocks-week-01, scored by annualised MPPM (gamma=10).
Deadline 2026-12-31 06:13 CST = 2026-12-30 17:13 ET, so only the
Mon/Tue/Wed NYSE sessions are safely inside the window: the bot must
reach >=10 fills by Wednesday's close and treats later sessions as
optional. Hard gates: >=10 window fills, >=80% of orders tagged
mf1.<commit8>.<n>, PREDICTED.json bind receipt (see live.py).

MPPM gamma=10 approx = mu - 5*sigma^2 (annualised), so variance is
expensive in isolation: backtest (3y Yahoo daily, 5bps cost, see
backtest.py) puts the pure MPPM-optimal gross near 0.3-0.45. But this
is a 3-session, top-heavy prize race ($40/$15/$10/... of $100) with a
zero floor below the paid ranks, so variance itself has positive prize
value. A 10y / 2,441-block simulation plus opponent-field Monte Carlo
found P(MPPM>0) nearly flat from gross 0.4 to 0.85 while expected
prize rose monotonically; we therefore run gross 0.85 with a 12.5%
single-name cap (raised from 11% so 7 picks can reach gross 0.85;
7 x 11% capped actual gross at 0.77), retaining ~15% cash for
fill-pace rotation. Parameter differences in-sample are
within noise (split-half MPPM of every variant collapses in half 2);
choices below favour robustness over the in-sample argmax:
  mom window 20d (5d looked better in-sample, turnover/noise worse),
  vol penalty exponent 0.5, 60d trend filter -10%, top 8,
  weights = 50% equal + 50% score-proportional, cap+redistribute
  (the old code capped without redistributing: target 0.75 became 0.51).

Execution safety lives in live.py; this module only computes target
weights and a delta order plan against current positions, so a rerun
in the same session is naturally idempotent.
"""
import argparse, json, math, statistics, sys, time, urllib.request, urllib.error

UNIVERSE = ["SPY", "QQQ", "IWM", "DIA", "XLK", "XLF", "XLE", "XLV",
            "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "BRK.B", "JPM"]
MOM = 20
VOLP = 0.5
TREND_MIN = -0.10
TOP_N = 8
MAX_NAME = 0.125       # venue cap is 0.25 of equity; 7 picks x 12.5% >= 0.85 gross
TARGET_GROSS = 0.85
HARD_GROSS = 0.95      # planner never plans past this
MIN_WEIGHT = 0.02
# Cumulative fill pace by session index (1-based). Gate is >=10 by
# session 3; pace targets carry buffer for rejects/partial fills.
FILL_PACE = {1: 7, 2: 11, 3: 14, 4: 16, 5: 18}


def _yahoo_closes(symbol, host):
    sym = symbol.replace(".", "-")
    url = (f"https://{host}/v8/finance/chart/{sym}?range=6mo&interval=1d")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read())
    q = data["chart"]["result"][0]["indicators"]["quote"][0]["close"]
    return [c for c in q if c]


def _stooq_closes(symbol):
    sym = symbol.replace(".", "-").lower() + ".us"
    url = f"https://stooq.com/q/d/l/?s={sym}&i=d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as r:
        lines = r.read().decode().strip().splitlines()
    out = []
    for line in lines[1:]:  # Date,Open,High,Low,Close,Volume
        parts = line.split(",")
        if len(parts) >= 5:
            try:
                out.append(float(parts[4]))
            except ValueError:
                pass
    return out


_SOURCE_DEAD = set()


def closes(symbol, days=90):
    """Daily closes; Yahoo query1 -> query2 -> Stooq fallback so a
    single data host outage cannot zero out a race session. A source
    that times out once is skipped for the rest of the run so 16
    symbols cannot each burn the full timeout chain."""
    sources = [("yahoo1", lambda: _yahoo_closes(symbol, "query1.finance.yahoo.com")),
               ("yahoo2", lambda: _yahoo_closes(symbol, "query2.finance.yahoo.com")),
               ("stooq", lambda: _stooq_closes(symbol))]
    for name, fetch in sources:
        if name in _SOURCE_DEAD:
            continue
        try:
            out = fetch()
            if len(out) >= 61:
                return out[-days:]
        except Exception as e:
            print(f"warn: data {symbol} {name}: {e}", file=sys.stderr)
            if isinstance(e, (TimeoutError, urllib.error.URLError)):
                _SOURCE_DEAD.add(name)
            time.sleep(1)
    return []


def score(cl):
    if len(cl) < 61:
        return None
    rets = [math.log(cl[i] / cl[i - 1]) for i in range(1, len(cl))]
    if cl[-1] / cl[-61] - 1 < TREND_MIN:
        return None
    mom = sum(rets[-MOM:])
    vol = statistics.pstdev(rets[-20:]) or 1e-9
    return mom / (vol * math.sqrt(MOM)) ** VOLP


def _cap_redistribute(w, cap, gross):
    for _ in range(30):
        over = sum(max(0.0, v - cap) for v in w.values())
        if over < 1e-9:
            break
        w = {s: min(cap, v) for s, v in w.items()}
        free = [s for s, v in w.items() if v < cap - 1e-9]
        if not free:
            break
        base = sum(w[s] for s in free)
        for s in free:
            w[s] += over * (w[s] / base if base else 1 / len(free))
    return {s: min(cap, v) for s, v in w.items()}


def target_weights(exclude=(), gross=TARGET_GROSS):
    """Returns (weights, ranked_symbols). Raises if data is too broken
    to trade on (>half the universe missing) — no blind trading."""
    scored, missing = [], 0
    for s in UNIVERSE:
        if s in exclude:
            continue
        cl = closes(s)
        if not cl:
            missing += 1
            continue
        sc = score(cl)
        if sc is not None and sc > 0:
            scored.append((sc, s))
    if missing > len(UNIVERSE) // 2:
        raise RuntimeError(f"market data missing for {missing} symbols; abort")
    scored.sort(reverse=True)
    ranked = [s for _, s in scored]
    picks = scored[:TOP_N]
    if not picks:
        return {"SPY": 0.30, "QQQ": 0.20}, ranked
    tot = sum(sc for sc, _ in picks)
    w = {s: gross * (0.5 / len(picks) + 0.5 * sc / tot) for sc, s in picks}
    w = _cap_redistribute(w, MAX_NAME, gross)
    w = {s: v for s, v in w.items() if v >= MIN_WEIGHT}
    if w:  # renormalise after dust removal, respecting cap
        g = sum(w.values())
        if g < gross:
            w = _cap_redistribute({s: v * gross / g for s, v in w.items()},
                                  MAX_NAME, gross)
    return w, ranked


def plan_orders(weights, ranked, positions, equity, cash,
                fills_so_far=0, session_idx=1):
    """Delta plan vs current positions (positions: {sym: market_value}).
    Returns list of {symbol, side, notional, why}. Sells first.
    Enforces: min trade size, hard gross cap, cash, and fill pace
    (extra small rotation clips only if pace would be missed — the
    >=10-fill gate is worth far more than a few bps of churn)."""
    thr = max(400.0, 0.004 * equity)
    orders = []
    for sym in sorted(set(weights) | set(positions)):
        delta = weights.get(sym, 0.0) * equity - positions.get(sym, 0.0)
        if abs(delta) >= thr:
            orders.append({"symbol": sym,
                           "side": "buy" if delta > 0 else "sell",
                           "notional": round(abs(delta), 2), "why": "delta"})
    # fill pace: first lower the threshold, then rotation clips
    pace = FILL_PACE.get(session_idx, 18)
    if fills_so_far + len(orders) < pace:
        have = {o["symbol"] for o in orders}
        for sym in sorted(set(weights) | set(positions)):
            if fills_so_far + len(orders) >= pace:
                break
            if sym in have:
                continue
            delta = weights.get(sym, 0.0) * equity - positions.get(sym, 0.0)
            if abs(delta) >= 200.0:
                orders.append({"symbol": sym,
                               "side": "buy" if delta > 0 else "sell",
                               "notional": round(abs(delta), 2),
                               "why": "pace-threshold"})
    if fills_so_far + len(orders) < pace and weights:
        # gross-neutral rotation: trim largest holding, add to the
        # next-ranked name not yet held (or smallest holding).
        clip = max(600.0, 0.008 * equity)
        held = {s: positions.get(s, 0.0) + sum(
            o["notional"] if o["side"] == "buy" else -o["notional"]
            for o in orders if o["symbol"] == s) for s in set(weights) | set(positions)}
        # Sells execute before buys, so a rotation sell may only draw
        # on shares actually held now (net of planned sells) — never
        # on a buy planned in this same batch (that would short/reject
        # on day 1 from flat).
        sellable = {s: positions.get(s, 0.0) - sum(
            o["notional"] for o in orders
            if o["symbol"] == s and o["side"] == "sell")
            for s in set(weights) | set(positions)}
        guard = 0
        while fills_so_far + len(orders) < pace and guard < 8:
            guard += 1
            big = max(sellable, key=lambda s: sellable[s]) if sellable else None
            nxt = next((s for s in ranked if held.get(s, 0) < clip), None)
            if big is not None and sellable[big] >= 2 * clip:
                orders.append({"symbol": big, "side": "sell",
                               "notional": round(clip, 2), "why": "pace-rotate"})
                held[big] -= clip
                sellable[big] -= clip
                if fills_so_far + len(orders) >= pace:
                    break
            add = nxt or min(weights, key=lambda s: held.get(s, 0))
            if held.get(add, 0) + clip > 0.13 * equity:
                break
            orders.append({"symbol": add, "side": "buy",
                           "notional": round(clip, 2), "why": "pace-rotate"})
            held[add] = held.get(add, 0) + clip
    # hard caps: post-trade gross and cash (sells counted at 90%)
    post = dict(positions)
    for o in orders:
        post[o["symbol"]] = post.get(o["symbol"], 0.0) + (
            o["notional"] if o["side"] == "buy" else -o["notional"])
    gross_post = sum(max(0.0, v) for v in post.values()) / equity
    if gross_post > HARD_GROSS:
        excess = (gross_post - HARD_GROSS) * equity
        for o in sorted([o for o in orders if o["side"] == "buy"],
                        key=lambda o: -o["notional"]):
            cut = min(excess, o["notional"] - 200.0)
            if cut > 0:
                o["notional"] = round(o["notional"] - cut, 2)
                excess -= cut
            if excess <= 0:
                break
        orders = [o for o in orders if o["notional"] >= 200.0]
    # Cap each sell at 99% of the position actually held: prices move
    # between the positions read and execution, and a sell notional
    # above the holding would short or reject. The 1% dust is picked
    # up by next session's delta plan (and counts as a fill).
    sold = {}
    for o in orders:
        if o["side"] == "sell":
            room = 0.99 * positions.get(o["symbol"], 0.0) - sold.get(o["symbol"], 0.0)
            o["notional"] = round(min(o["notional"], max(0.0, room)), 2)
            sold[o["symbol"]] = sold.get(o["symbol"], 0.0) + o["notional"]
    orders = [o for o in orders if o["notional"] >= 200.0]
    buys = sum(o["notional"] for o in orders if o["side"] == "buy")
    sells = sum(o["notional"] for o in orders if o["side"] == "sell")
    budget = cash + 0.9 * sells
    if buys > budget:
        if budget <= 0:
            orders = [o for o in orders if o["side"] == "sell"]
        else:
            f = budget / buys
            for o in orders:
                if o["side"] == "buy":
                    o["notional"] = round(o["notional"] * f, 2)
            orders = [o for o in orders if o["notional"] >= 200.0]
    orders.sort(key=lambda o: 0 if o["side"] == "sell" else 1)
    return orders


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gross", type=float, default=TARGET_GROSS)
    args = ap.parse_args()
    w, ranked = target_weights(gross=args.gross)
    print("ranked:", ranked)
    print("target weights:", json.dumps({k: round(v, 4) for k, v in
                                         sorted(w.items(), key=lambda x: -x[1])}, indent=2))
    print("gross:", round(sum(w.values()), 4), "names:", len(w))
    plan = plan_orders(w, ranked, {}, 100000.0, 100000.0, 0, 1)
    print("day-1 plan from flat:", json.dumps(plan, indent=2))
    print(f"planned fills day1: {len(plan)} (pace {FILL_PACE[1]})")
    print("dry-run only; live execution is live.py (paper).")


if __name__ == "__main__":
    main()
