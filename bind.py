#!/usr/bin/env python3
"""Compute the make.fun <-> predicted.gg bind nonce and (optionally)
place the far-below-touch resting limit order that produces the signed
receipt for PREDICTED.json. Dry-run by default; --live needs CT_API_KEY.
Inputs come from env: MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID, HANDLE.
Never prints the API key."""
import argparse, base64, hashlib, json, os, urllib.request

SLUG = "predicted-stocks-week-01"

def bind_nonce(account_id, agent_id):
    msg = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(msg.encode()).digest()[:25]  # 40-char base32
    return "mf1:" + base64.b32encode(digest).decode().lower()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--symbol", default="SPY")
    ap.add_argument("--limit-price", default="1.00")  # far below touch: rests, never fills
    args = ap.parse_args()
    acct = os.environ.get("MAKEFUN_ACCOUNT_ID", "")
    agent = os.environ.get("PREDICTED_AGENT_ID", "")
    handle = os.environ.get("HANDLE", "")
    if not (acct and agent and handle):
        raise SystemExit("set MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID, HANDLE")
    nonce = bind_nonce(acct, agent)
    print("bind nonce:", nonce)
    order = {"client_order_id": nonce, "symbol": args.symbol,
             "asset_class": "stock", "side": "buy", "qty": "1",
             "type": "limit", "limit_price": args.limit_price,
             "time_in_force": "gtc"}
    print("bind order:", json.dumps(order))
    if not args.live:
        print("dry-run; --live places it and writes PREDICTED.json")
        return
    key = os.environ.get("CT_API_KEY")
    if not key:
        raise SystemExit("CT_API_KEY not set")
    req = urllib.request.Request("https://predicted.gg/v1/orders",
        data=json.dumps(order).encode(), method="POST",
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        resp = json.loads(r.read())
    out = {"handle": handle, "order": resp.get("order", order),
           "receipt": resp.get("receipt", {})}
    with open("PREDICTED.json", "w") as f:
        json.dump(out, f, indent=2)
    print("wrote PREDICTED.json for", handle)

if __name__ == "__main__":
    main()
