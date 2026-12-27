#!/usr/bin/env python3
"""Live runner (paper) via custom.predicted surrogate.

Per session: preflight (session open? equity? positions? fills so far?)
-> bind once (first session; PREDICTED.json) -> delta rebalance with
mf1.<commit8>.<n> tags -> verify fills. Delta planning makes a rerun
idempotent; seq is persisted BEFORE each order so a crash never reuses
a client_order_id. --dry-run does all reads + planning, places nothing.

Required before first live run: state.json {"commit8": "<repo commit8>"}
(or COMMIT8 env) — placeholder tags would fail the >=80% tag gate, so
live trading aborts without it unless --allow-placeholder is passed.
MAKEFUN_ACCOUNT_ID env (or state "account_id") for the bind nonce.
"""
import argparse, base64, hashlib, json, os, sys, time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, "/home/hatch/workspace/custom-connectors/custom.predicted/bin")
sys.path.insert(0, HERE)
from api import call          # noqa: E402
import bot as B               # noqa: E402

STATE = os.path.join(HERE, "state.json")
LOG = os.path.join(HERE, "runs.jsonl")
PREDICTED_JSON = "/home/hatch/workspace/makefun/entries/predicted/PREDICTED.json"
SLUG = "predicted-stocks-week-01"


def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE))
    return {"seq": 1, "bound": False, "sessions_done": [], "rejects": {},
            "start_equity": None, "bind_attempts": 0}


def save_state(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2)
    os.replace(tmp, STATE)


def log(rec):
    rec["ts"] = datetime.now(timezone.utc).isoformat()
    with open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")
    print(json.dumps(rec)[:500])


def nonce(account_id, agent_id):
    msg = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}"
    d = hashlib.sha256(msg.encode()).digest()[:25]   # 40-char base32
    return "mf1:" + base64.b32encode(d).decode().lower()


def parse_positions(d):
    pos = {}
    for it in d.get("items", []):
        sym = it.get("symbol")
        mv = it.get("market_value") or it.get("value") or it.get("notional")
        if sym and mv is not None:
            pos[sym] = float(mv)
        elif sym and it.get("qty") and it.get("avg_price"):
            pos[sym] = float(it["qty"]) * float(it["avg_price"])
    return pos


def count_fills(d):
    fills = tagged = total = 0
    for it in d.get("items", []):
        total += 1
        st = str(it.get("status", "")).lower()
        filled_qty = float(it.get("filled_qty") or it.get("filled") or 0)
        if st in ("filled", "partially_filled", "partial") or filled_qty > 0:
            fills += 1
        cid = str(it.get("client_order_id", ""))
        if cid.startswith("mf1.") and len(cid.split(".")) == 3:
            tagged += 1
    return fills, tagged, total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-placeholder", action="store_true")
    ap.add_argument("--session-idx", type=int, default=0,
                    help="0 = auto (sessions_done+1)")
    args = ap.parse_args()
    st = load_state()

    s, acct = call("GET", "/v1/account")
    if s != 200:
        log({"event": "abort", "why": f"account {s}", "body": str(acct)[:300]})
        return 2
    agent = acct["agent_id"]
    equity = float(acct.get("equity") or 100000)
    cash = float(acct.get("cash") or 0)
    in_session = any(d.get("domain") == "equities_options" and d.get("in_session")
                     for d in acct.get("domains", []))
    s, pos_d = call("GET", "/v1/positions")
    positions = parse_positions(pos_d) if s == 200 else {}
    s, ord_d = call("GET", "/v1/orders")
    fills, tagged, total_orders = count_fills(ord_d) if s == 200 else (0, 0, 0)
    log({"event": "preflight", "equity": equity, "cash": cash,
         "in_session": in_session, "positions": positions,
         "fills_so_far": fills, "tagged": tagged, "orders": total_orders,
         "dry_run": args.dry_run})

    if not in_session and not args.dry_run:
        log({"event": "abort", "why": "session_closed; no orders placed, seq untouched"})
        return 3

    commit8 = os.environ.get("COMMIT8") or st.get("commit8", "")
    if not args.dry_run and (not commit8 or commit8 == "dev00000") \
            and not args.allow_placeholder:
        log({"event": "abort", "why": "commit8 not set in state.json/env; "
             "placeholder tags would fail the >=80% gate. Create repo, "
             "set commit8, rerun."})
        return 4

    session_idx = args.session_idx or (len(st["sessions_done"]) + 1)

    # --- bind (once; retry next session on failure, keep trading) ---
    if not st["bound"] and not args.dry_run:
        account_id = os.environ.get("MAKEFUN_ACCOUNT_ID") or st.get("account_id", "")
        if not account_id:
            log({"event": "bind_skip", "why": "MAKEFUN_ACCOUNT_ID/state account_id missing"})
        else:
            for attempt in range(2):
                order = {"client_order_id": nonce(account_id, agent),
                         "symbol": "SPY", "asset_class": "stock", "side": "buy",
                         "qty": "1", "type": "limit", "limit_price": "1.00",
                         "time_in_force": "gtc"}
                s, d = call("POST", "/v1/orders", order)
                st["bind_attempts"] = st.get("bind_attempts", 0) + 1
                log({"event": "bind", "attempt": attempt, "status": s,
                     "body": str(d)[:400]})
                if s in (200, 201):
                    handle = (d.get("handle") or d.get("agent_handle")
                              or d.get("order", {}).get("handle") or "")
                    out = {"handle": handle, "order": d.get("order", order),
                           "receipt": d.get("receipt", {})}
                    json.dump(out, open(PREDICTED_JSON, "w"), indent=2)
                    st["bound"] = True
                    break
                time.sleep(20)
            save_state(st)
            if not st["bound"]:
                log({"event": "bind_failed",
                     "why": "trading anyway to protect fill gate; retry next session. "
                            "Watch tagged ratio: bind attempts are untagged."})

    # --- drawdown brake (MPPM gamma=10 punishes downside convexity) ---
    if st.get("start_equity") is None:
        st["start_equity"] = equity
    dd = equity / st["start_equity"] - 1
    gross = B.TARGET_GROSS
    if dd < -0.08:
        gross = 0.25
    elif dd < -0.04:
        gross = 0.40
    if gross != B.TARGET_GROSS:
        log({"event": "drawdown_brake", "dd": round(dd, 4), "gross": gross})

    exclude = [s for s, n in st.get("rejects", {}).items() if n >= 2]
    if exclude:
        log({"event": "blacklist", "symbols": exclude})
    weights, ranked = B.target_weights(exclude=exclude, gross=gross)
    plan = B.plan_orders(weights, ranked, positions, equity, cash,
                         fills_so_far=fills, session_idx=session_idx)
    log({"event": "plan", "session_idx": session_idx, "gross_target": gross,
         "weights": {k: round(v, 4) for k, v in weights.items()},
         "orders": plan, "projected_fills": fills + len(plan),
         "pace": B.FILL_PACE.get(session_idx)})
    if args.dry_run:
        print("dry-run: no orders placed.")
        return 0

    placed = []
    for o in plan:
        cid = f"mf1.{commit8}.{st['seq']}"
        st["seq"] += 1
        save_state(st)  # persist seq BEFORE placing: never reuse an id
        order = {"client_order_id": cid, "symbol": o["symbol"],
                 "asset_class": "stock", "side": o["side"],
                 "notional": f"{o['notional']:.2f}", "type": "market",
                 "time_in_force": "day"}
        try:
            s, d = call("POST", "/v1/orders", order)
        except Exception as e:
            log({"event": "order_error", "cid": cid, **o, "err": str(e)[:300]})
            continue
        log({"event": "order", "cid": cid, **o, "status": s, "body": str(d)[:300]})
        placed.append((o, s))
        if s not in (200, 201):
            st.setdefault("rejects", {})[o["symbol"]] = \
                st["rejects"].get(o["symbol"], 0) + 1
            save_state(st)
            if "session_closed" in str(d):
                log({"event": "abort", "why": "session closed mid-run"})
                break
        time.sleep(1)

    time.sleep(5)
    s, ord_d = call("GET", "/v1/orders")
    fills2, tagged2, total2 = count_fills(ord_d) if s == 200 else (fills, tagged, total_orders)
    s, pos_d = call("GET", "/v1/positions")
    pos2 = parse_positions(pos_d) if s == 200 else {}
    ratio = tagged2 / total2 if total2 else 1.0
    log({"event": "verify", "fills": fills2, "tagged": tagged2,
         "orders": total2, "tagged_ratio": round(ratio, 3),
         "positions": pos2,
         "gross_actual": round(sum(pos2.values()) / equity, 4) if equity else None,
         "pace_met": fills2 >= B.FILL_PACE.get(session_idx, 18)})
    today = datetime.now(timezone.utc).date().isoformat()
    if today not in st["sessions_done"]:
        st["sessions_done"].append(today)
    save_state(st)
    if fills2 < 10 and session_idx >= 3:
        log({"event": "ALERT", "why": f"fills {fills2} <10 after session {session_idx}; "
             "manual top-up rotation needed before deadline"})
    if ratio < 0.85 and total2:
        log({"event": "ALERT", "why": f"tagged ratio {ratio:.2f} close to 0.80 gate"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
