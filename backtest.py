#!/usr/bin/env python3
"""Parameter sensitivity for the race bot: 3y Yahoo daily, rebalance
every 3 sessions (race length), 5bps cost on traded notional, scored
by annualised MPPM gamma=10. In-sample and noisy by construction —
used to reject fragile settings, not to pick an argmax.
Run: python3 backtest.py   (fetches Yahoo, caches px_cache.json)"""
import json, math, os, statistics, urllib.request

U = ["SPY", "QQQ", "IWM", "DIA", "XLK", "XLF", "XLE", "XLV",
     "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "BRK.B", "JPM"]
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "px_cache.json")


def load():
    if os.path.exists(CACHE):
        return json.load(open(CACHE))
    out = {}
    for s in U:
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/"
               f"{s.replace('.', '-')}?range=3y&interval=1d")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        d = json.loads(urllib.request.urlopen(req, timeout=20).read())
        r = d["chart"]["result"][0]
        out[s] = [[t, c] for t, c in zip(r["timestamp"],
                   r["indicators"]["quote"][0]["close"]) if c]
    json.dump(out, open(CACHE, "w"))
    return out


px = load()
P = {s: [c for _, c in px[s]] for s in U}
N = len(P["SPY"])
R = {s: [0] + [math.log(P[s][i] / P[s][i - 1]) for i in range(1, N)] for s in U}


def weights(i, mom=20, volp=0.5, gross=0.85, cap=0.125, topn=8,
            scheme="blend", trend=-0.10, redist=True):
    sc = {}
    for s in U:
        m = sum(R[s][i - mom + 1:i + 1])
        v = statistics.pstdev(R[s][i - 19:i + 1]) or 1e-9
        if trend is not None and P[s][i] / P[s][i - 60] - 1 < trend:
            continue
        val = m / (v * math.sqrt(mom)) ** volp
        if val > 0:
            sc[s] = val
    picks = sorted(sc.items(), key=lambda x: -x[1])[:topn]
    if not picks:
        return {"SPY": 0.3, "QQQ": 0.2}
    tot = sum(v for _, v in picks)
    if scheme == "equal":
        raw = {s: 1 / len(picks) for s, _ in picks}
    elif scheme == "score":
        raw = {s: v / tot for s, v in picks}
    else:
        raw = {s: 0.5 / len(picks) + 0.5 * v / tot for s, v in picks}
    w = {s: gross * v for s, v in raw.items()}
    if not redist:
        return {s: min(cap, v) for s, v in w.items()}
    for _ in range(20):
        over = sum(max(0, v - cap) for v in w.values())
        if over < 1e-9:
            break
        w = {s: min(cap, v) for s, v in w.items()}
        free = [s for s, v in w.items() if v < cap - 1e-9]
        if not free:
            break
        base = sum(w[s] for s in free)
        for s in free:
            w[s] += over * (w[s] / base if base else 1 / len(free))
    return {s: min(cap, v) for s, v in w.items() if v > 0.001}


def run(rebal=3, cost_bps=5, **kw):
    w, rets, fills, sessions = {}, [], 0, 0
    for i in range(70, N - 1):
        c = 0
        if (i - 70) % rebal == 0:
            tw = weights(i, **kw)
            sessions += 1
            d = sum(abs(tw.get(s, 0) - w.get(s, 0)) for s in set(tw) | set(w))
            fills += sum(1 for s in set(tw) | set(w)
                         if abs(tw.get(s, 0) - w.get(s, 0)) > 0.005)
            w, c = tw, d * cost_bps / 1e4
        r = sum(w.get(s, 0) * (math.exp(R[s][i + 1]) - 1) for s in w) - c
        rets.append(r)
        w = {s: v * math.exp(R[s][i + 1]) / (1 + r) for s, v in w.items()}
    return rets, fills / max(sessions, 1)


def mppm(rets, gamma=10):
    return 252 / (1 - gamma) * math.log(
        sum((1 + r) ** (1 - gamma) for r in rets) / len(rets))


def show(label, **kw):
    r, f = run(**kw)
    mu = statistics.mean(r) * 252
    sd = statistics.pstdev(r) * math.sqrt(252)
    print(f"{label:34s} mu{mu:+.3f} vol{sd:.3f} Sharpe{mu/sd:+.2f} "
          f"MPPM{mppm(r):+.3f} fills/rebal{f:.1f}")


if __name__ == "__main__":
    print("== old bot (gross.75 cap.15 score no-redist) vs shipped ==")
    show("old", gross=0.75, cap=0.15, volp=1.0, scheme="score",
         trend=-0.05, redist=False)
    show("shipped")
    print("== gross ==")
    for g in [0.3, 0.45, 0.55, 0.7, 0.9, 1.0]:
        show(f"gross={g}", gross=g)
    print("== mom / volp / cap / scheme / trend ==")
    for m in [5, 10, 20, 40, 60]:
        show(f"mom={m}", mom=m)
    for v in [0, 0.5, 1.0, 1.5]:
        show(f"volp={v}", volp=v)
    for c in [0.08, 0.11, 0.15, 0.25]:
        show(f"cap={c}", cap=c)
    for s in ["blend", "equal", "score"]:
        show(f"scheme={s}", scheme=s)
    for t in [None, -0.10, -0.05, 0.0]:
        show(f"trend={t}", trend=t)
    print("== rebal / cost ==")
    for rb in [1, 3, 5]:
        show(f"rebal={rb}", rebal=rb)
    for cb in [0, 5, 15]:
        show(f"cost={cb}bps", cost_bps=cb)
    r, _ = run()
    h = len(r) // 2
    print(f"shipped split-half MPPM {mppm(r[:h]):+.3f} / {mppm(r[h:]):+.3f}"
          "  (in-sample warning: half-2 collapse is typical here)")
