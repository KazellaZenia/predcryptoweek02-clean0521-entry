"""Bind-by-receipt helper for predicted-crypto-week-02 (stdlib only).

Computes the deterministic bind nonce
  mf1: + first 40 chars of lowercase unpadded RFC 4648 base32 of
  sha256("makefun predicted bind v1\n<slug>\n<makefun_account_id>\n<agent_id>")
places one far-below-touch resting BTC-USD limit buy (qty 0.0001 at $1,
asset_class crypto, gtc) carrying that nonce as client_order_id, and writes
PREDICTED.json {"handle", "order", "receipt"} at the repository root.
The resting order never fills, so it adds no fill to the record.

Environment (never commit keys):
  PREDICTED_AGENT_FILE  JSON file (mode 600) with api_key, agent_id, handle
  MAKEFUN_ACCOUNT_ID    make.fun account id
  COMPETITION_SLUG      default predicted-crypto-week-02
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    encoded = base64.b32encode(hashlib.sha256(preimage).digest())
    return "mf1:" + encoded.decode("ascii").rstrip("=").lower()[:40]


def main() -> int:
    agent = json.loads(Path(os.environ["PREDICTED_AGENT_FILE"]).read_text())
    slug = os.environ.get("COMPETITION_SLUG", "predicted-crypto-week-02")
    nonce = bind_nonce(slug, os.environ["MAKEFUN_ACCOUNT_ID"], agent["agent_id"])
    order_request = {
        "client_order_id": nonce, "symbol": "BTC-USD", "asset_class": "crypto",
        "side": "buy", "type": "limit", "qty": "0.0001", "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = Request(
        f"{API_BASE}/v1/orders", data=json.dumps(order_request).encode(),
        method="POST",
        headers={"Accept": "application/json", "Content-Type": "application/json",
                 "User-Agent": "steady-trend-desk/1.0",
                 "Authorization": f"Bearer {agent['api_key']}"})
    try:
        with urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode())
    except HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:400]}",
              file=sys.stderr)
        return 1
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print("unexpected response: expected {order, receipt}", file=sys.stderr)
        return 1
    out = Path(__file__).resolve().parent / "PREDICTED.json"
    out.write_text(json.dumps(
        {"handle": agent["handle"], "order": order, "receipt": receipt},
        indent=2) + "\n")
    print(f"bound @{agent['handle']} nonce={nonce} "
          f"order_id={receipt.get('order_id')} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
