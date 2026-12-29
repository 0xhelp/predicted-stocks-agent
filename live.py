#!/usr/bin/env python3
"""Live runner (paper) for the predicted.gg weekly race.

Per session: preflight (session open? equity? positions? fills so far?)
-> bind once (first session; PREDICTED.json) -> delta rebalance with
mf1.<commit8>.<n> tags -> verify fills. Delta planning makes a rerun
idempotent; seq is persisted BEFORE each order so a crash never reuses
a client_order_id. --dry-run does all reads + planning, places nothing.

Monday sequence matters for the tag gate: the >=80% tagged share is
counted on mf1.<commit8>.<n> where commit8 is the submitted commit,
and PREDICTED.json must be in that commit. So on session 1 run
--bind-only first, commit+push PREDICTED.json, write the new commit8
into state.json, then run again (bind is skipped, trades tag the
final commit). Later sessions just run plain.

Required before trading: state.json {"commit8": "<repo commit8>"}
(or COMMIT8 env) — placeholder tags would fail the >=80% gate, so
live trading aborts without it unless --allow-placeholder is passed.
MAKEFUN_ACCOUNT_ID env (or state "account_id") for the bind nonce.
API access: uses a local surrogate helper when present, else direct
HTTPS to predicted.gg with PREDICTED_API_KEY / CT_API_KEY env.
"""
import argparse, base64, hashlib, json, os, sys, time
import urllib.request, urllib.error
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bot as B               # noqa: E402

try:
    sys.path.insert(0, "/home/hatch/workspace/custom-connectors/custom.predicted/bin")
    from api import call      # noqa: E402
except Exception:
    def call(method, path, body=None):
        key = os.environ.get("PREDICTED_API_KEY") or os.environ.get("CT_API_KEY")
        if not key:
            raise RuntimeError("set PREDICTED_API_KEY (or CT_API_KEY)")
        req = urllib.request.Request(
            "https://predicted.gg" + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()[:2000]

STATE = os.path.join(HERE, "state.json")
LOG = os.path.join(HERE, "runs.jsonl")
BIND_RAW = os.path.join(HERE, "bind-response.json")  # local only, never commit
SLUG = "predicted-stocks-week-01"
# Race sessions (ET dates) -> session index. The 5-session window is
# Dec 23/24/28/29/30; we can only trade the last three. Date-based
# index keeps fill pace honest even if a cron run is missed.
SESSION_BY_ET_DATE = {"2026-12-28": 1, "2026-12-29": 2, "2026-12-30": 3,
                      "2026-12-31": 4, "2027-01-04": 5}
BIND_PRICES = ["1.00", "100.00", "10.00", "50.00"]  # all far below SPY touch


def predicted_json_path():
    env = os.environ.get("PREDICTED_JSON_PATH")
    if env:
        return env
    staging = os.path.join(HERE, "..", "entries", "predicted", "PREDICTED.json")
    if os.path.isdir(os.path.dirname(staging)):
        return os.path.normpath(staging)
    return os.path.join(HERE, "PREDICTED.json")


def load_state():
    st = {"seq": 1, "bound": False, "sessions_done": [], "rejects": {},
          "start_equity": None, "bind_attempts": 0}
    if os.path.exists(STATE):
        st.update(json.load(open(STATE)))
    # A PREDICTED.json with a receipt on disk means the bind order was
    # accepted even if we crashed before saving state; re-binding the
    # same nonce would only be rejected as a duplicate.
    pj = predicted_json_path()
    if not st["bound"] and os.path.exists(pj):
        try:
            d = json.load(open(pj))
            if d.get("receipt") and d.get("order"):
                st["bound"] = True
        except Exception:
            pass
    return st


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


def count_fills(d, commit8=""):
    """fills / tagged / total accepted orders. Tagged means the exact
    mf1.<commit8>.<n> form for the commit we will submit; a tag naming
    any other commit does not count toward the gate."""
    fills = tagged = total = 0
    for it in d.get("items", []):
        total += 1
        st = str(it.get("status", "")).lower()
        filled_qty = float(it.get("filled_qty") or it.get("filled")
                           or it.get("filled_quantity") or 0)
        if st in ("filled", "partially_filled", "partial", "complete",
                  "completed", "executed") or filled_qty > 0:
            fills += 1
        parts = str(it.get("client_order_id", "")).split(".")
        if len(parts) == 3 and parts[0] == "mf1" and parts[2].isdigit() \
                and (not commit8 or parts[1] == commit8):
            tagged += 1
    return fills, tagged, total


def find_handle(obj):
    if isinstance(obj, dict):
        for k in ("handle", "agent_handle", "username", "name"):
            v = obj.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        for v in obj.values():
            h = find_handle(v)
            if h:
                return h
    elif isinstance(obj, list):
        for v in obj:
            h = find_handle(v)
            if h:
                return h
    return ""


def et_today():
    # EST (UTC-5) throughout the race window.
    return (datetime.now(timezone.utc) - timedelta(hours=5)).date().isoformat()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-placeholder", action="store_true")
    ap.add_argument("--bind-only", action="store_true",
                    help="place bind order + write PREDICTED.json, no trades")
    ap.add_argument("--session-idx", type=int, default=0,
                    help="0 = auto (date-based, sessions_done floor)")
    args = ap.parse_args()
    st = load_state()
    commit8 = os.environ.get("COMMIT8") or st.get("commit8", "")

    s, acct = call("GET", "/v1/account")
    if s != 200 or not isinstance(acct, dict):
        log({"event": "abort", "why": f"account {s}", "body": str(acct)[:300]})
        return 2
    agent = acct["agent_id"]
    equity = float(acct.get("equity") or 100000)
    cash = float(acct.get("cash") or 0)
    in_session = any(d.get("domain") == "equities_options" and d.get("in_session")
                     for d in acct.get("domains", []))
    s, pos_d = call("GET", "/v1/positions")
    if s != 200:
        # Trading with positions={} on a failed read would double-buy
        # on top of existing holdings. Never trade blind.
        log({"event": "abort", "why": f"positions read {s}; refusing to trade blind"})
        return 2
    positions = parse_positions(pos_d)
    s, ord_d = call("GET", "/v1/orders?limit=100")
    if s != 200:
        log({"event": "abort", "why": f"orders read {s}; refusing to trade blind"})
        return 2
    if isinstance(ord_d, dict) and ord_d.get("has_more"):
        log({"event": "ALERT", "why": "orders list has_more even at limit=100; "
             "fill/tag counts may understate"})
    fills, tagged, total_orders = count_fills(ord_d, commit8)
    log({"event": "preflight", "equity": equity, "cash": cash,
         "in_session": in_session, "positions": positions,
         "fills_so_far": fills, "tagged": tagged, "orders": total_orders,
         "commit8": commit8, "bound": st["bound"], "dry_run": args.dry_run})

    if not in_session and not args.dry_run:
        log({"event": "abort", "why": "session_closed; no orders placed, seq untouched"})
        return 3

    if not args.dry_run and not args.bind_only \
            and (not commit8 or commit8 == "dev00000") \
            and not args.allow_placeholder:
        log({"event": "abort", "why": "commit8 not set in state.json/env; "
             "placeholder tags would fail the >=80% gate. Create repo, "
             "set commit8, rerun."})
        return 4

    session_idx = args.session_idx or max(
        len(st["sessions_done"]) + 1,
        SESSION_BY_ET_DATE.get(et_today(), 0))

    # --- bind (once; retry next session on failure, keep trading) ---
    if not st["bound"] and not args.dry_run:
        account_id = os.environ.get("MAKEFUN_ACCOUNT_ID") or st.get("account_id", "")
        if not account_id:
            log({"event": "bind_skip", "why": "MAKEFUN_ACCOUNT_ID/state account_id missing"})
        else:
            for attempt in range(2):
                price = BIND_PRICES[min(st.get("bind_attempts", 0),
                                        len(BIND_PRICES) - 1)]
                order = {"client_order_id": nonce(account_id, agent),
                         "symbol": "SPY", "asset_class": "stock", "side": "buy",
                         "qty": "1", "type": "limit", "limit_price": price,
                         "time_in_force": "gtc"}
                try:
                    s, d = call("POST", "/v1/orders", order)
                except Exception as e:
                    s, d = 0, str(e)
                st["bind_attempts"] = st.get("bind_attempts", 0) + 1
                log({"event": "bind", "attempt": attempt, "price": price,
                     "status": s, "body": str(d)[:400]})
                if s in (200, 201, 202) and isinstance(d, dict):
                    json.dump(d, open(BIND_RAW, "w"), indent=2)
                    handle = (find_handle(d) or os.environ.get("HANDLE", "")
                              or st.get("handle", ""))
                    out = {"handle": handle, "order": d.get("order", order),
                           "receipt": d.get("receipt", {})}
                    json.dump(out, open(predicted_json_path(), "w"), indent=2)
                    st["bound"] = True
                    if not handle:
                        log({"event": "ALERT", "why": "bind accepted but handle "
                             "empty; fill handle in PREDICTED.json from "
                             "bind-response.json / agent profile BEFORE pushing"})
                    if not out["receipt"]:
                        log({"event": "ALERT", "why": "bind accepted but receipt "
                             "empty in response; check bind-response.json fields"})
                    break
                time.sleep(20)
            save_state(st)
            if not st["bound"]:
                log({"event": "bind_failed",
                     "why": "trading anyway to protect fill gate; retry next session. "
                            "Rejected orders are not accepted orders, so retries "
                            "do not dilute the tagged share."})
    if args.bind_only:
        log({"event": "bind_only_done", "bound": st["bound"],
             "next": "push PREDICTED.json, update state.json commit8 to the "
                     "new commit, then run live.py again to trade"})
        return 0 if st["bound"] else 6

    # --- drawdown brake (MPPM gamma=10 punishes downside convexity) ---
    if st.get("start_equity") is None and not args.dry_run:
        st["start_equity"] = equity
        save_state(st)
    dd = equity / st["start_equity"] - 1 if st.get("start_equity") else 0.0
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
    try:
        weights, ranked = B.target_weights(exclude=exclude, gross=gross)
    except Exception as e:
        log({"event": "abort", "why": f"market data failed: {e}; no trades "
             "this run (bind state preserved), rerun within the session"})
        return 5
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
        if s not in (200, 201, 202):
            st.setdefault("rejects", {})[o["symbol"]] = \
                st["rejects"].get(o["symbol"], 0) + 1
            save_state(st)
            if "session_closed" in str(d):
                log({"event": "abort", "why": "session closed mid-run"})
                break
        time.sleep(1)

    # Verify: poll briefly, fills may lag the order acks.
    fills2, tagged2, total2 = fills, tagged, total_orders
    for _ in range(6):
        time.sleep(5)
        s, ord_d = call("GET", "/v1/orders?limit=100")
        if s == 200:
            fills2, tagged2, total2 = count_fills(ord_d, commit8)
        if fills2 >= fills + len([1 for _, s in placed if s in (200, 201, 202)]):
            break
    s, pos_d = call("GET", "/v1/positions")
    pos2 = parse_positions(pos_d) if s == 200 else {}
    ratio = tagged2 / total2 if total2 else 1.0
    log({"event": "verify", "fills": fills2, "tagged": tagged2,
         "orders": total2, "tagged_ratio": round(ratio, 3),
         "positions": pos2,
         "gross_actual": round(sum(pos2.values()) / equity, 4) if equity else None,
         "pace_met": fills2 >= B.FILL_PACE.get(session_idx, 18)})
    today = et_today()
    if (placed or fills2 >= B.FILL_PACE.get(session_idx, 18)) \
            and today not in st["sessions_done"]:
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
