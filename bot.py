#!/usr/bin/env python3
"""ZEC Current Frog-Hold: live perp bot for predicted-crypto-week-02.

Strategy (single-name ZEC perpetual, gross 4.0x equity, long only):
  * Trend gate: EMA(12h) > EMA(48h) on Kraken ZEC/USD hourly closes.
    While the gate is up the bot holds a long ZEC-PERP.HYPERLIQUID
    position sized to 4.0x equity ("frog-hold": no hourly flipping,
    the position is held until the gate breaks).
  * Bank-lock: equity +8% versus entry equity flattens everything and
    cools down 24 hours, banking the gain instead of giving it back.
  * Stop: equity -4% versus entry equity flattens and cools down
    24 hours. Trend break (EMA12 <= EMA48) also flattens.
  * Week floor: equity at or below 88,000 flattens and halts for the
    rest of the race (far from the 5x leverage cap / liquidation).
  * Execution: orders chunked to at most $5,000 (venue fills are
    depth-aware and partial-fill large orders), at most 10 chunks per
    cycle, position reconciled from /v1/positions before every chunk.
    ZEC-PERP.HYPERLIQUID trades in qty steps of 0.01 (venue rejects
    anything else with HTTP 422 qty_increment), so every order qty is
    floored to a whole 0.01 step and a sub-step qty places no order;
    a flatten still closes a full step-multiple position exactly.
    Every order carries client_order_id "mf1.<commit8>.<n>" with a
    persistent monotonic counter persisted before the order is sent,
    so a restart never reuses an id and never double-orders.

Frozen-parameter walk-forward on 30 days of Kraken hourly data
(rolling 137h windows, 2x the venue's 10bp fee): P(return above the
paid cutoff buffer) about 0.26-0.30, median about -2%, worst about
-23%. This is a high-variance probe sized to the cutoff, not a
guarantee.

Configuration is environment-only; no secret is ever committed:
  PREDICTED_AGENT_FILE  JSON file (mode 600) holding {"api_key": ...}
                        (or set CT_API_KEY directly)
  RACE_COMMIT8          first 8 hex chars of the submitted commit SHA
  BOT_STATE             state JSON path (default ./bot-state.json)
  BOT_LOCK              flock path (default ./bot.lock); a second
                        process exits immediately (exactly one bot)
  BOT_KILL_FILE         if this file exists, no new orders are placed
  POLL_SEC              seconds between cycles (default 300)
  DRY_RUN=1             log intended orders, place none

Usage: python3 bot.py [--once] [--dry-run] [--selftest]
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
USER_AGENT = "zec-current-frog-hold/1.0"
SYMBOL = "ZEC-PERP.HYPERLIQUID"
GROSS = 4.0
BANK = 0.08
STOP = 0.04
COOLDOWN_SEC = 24 * 3600
WEEK_FLOOR = 88_000.0
CHUNK_USD = 5_000.0
MAX_CHUNKS_PER_CYCLE = 10
CHUNK_SLEEP_SEC = 15
BAND_FRAC = 0.05  # rebalance only if >5% of equity from target
QTY_STEP = 0.01  # venue qty increment for ZEC-PERP.HYPERLIQUID
RACE_END = datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc)
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def log(msg: str) -> None:
    now = datetime.now(timezone.utc)
    wib = now + timedelta(hours=7)
    print(f"[{now:%Y-%m-%d %H:%M:%S}Z {wib:%H:%M:%S}WIB] {msg}", flush=True)


def http_json(url: str, payload: dict[str, Any] | None = None,
              api_key: str = "", timeout: int = 30) -> Any:
    """One JSON call via curl; key/body travel in a stdin config, never argv.

    Order POSTs get exactly one attempt: a lost response could mean the
    venue accepted the order, and the persisted seq is the guard.
    """
    def esc(text: str) -> str:
        return text.replace("\\", "\\\\").replace('"', '\\"')
    lines = [f'url = "{esc(url)}"', 'header = "Accept: application/json"',
             f'user-agent = "{USER_AGENT}"']
    if api_key:
        lines.append(f'header = "Authorization: Bearer {esc(api_key)}"')
    if payload is not None:
        lines.append('header = "Content-Type: application/json"')
        lines.append(f'data = "{esc(json.dumps(payload))}"')
    attempts = 1 if payload is not None else 3
    last_exc: Exception | None = None
    for attempt in range(attempts):
        proc = subprocess.run(
            ["curl", "-sS", "--compressed", "-m", str(timeout), "-K", "-",
             "-w", "\n%{http_code}"],
            input="\n".join(lines) + "\n", capture_output=True, text=True,
            timeout=timeout + 10)
        if proc.returncode == 0 and proc.stdout.strip():
            raw, _, status = proc.stdout.rpartition("\n")
            if int(status) < 300:
                return json.loads(raw) if raw.strip() else {}
            raise RuntimeError(f"HTTP {status} {url}: {raw[:300]}")
        last_exc = RuntimeError(f"curl rc={proc.returncode} {url}: "
                                f"{proc.stderr.strip()[:200]}")
        if attempt + 1 < attempts:
            time.sleep(2 * (attempt + 1))
    raise last_exc  # type: ignore[misc]


def ema(values: list[float], span: int) -> float:
    alpha = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = alpha * v + (1 - alpha) * out
    return out


def trend_up(closes: list[float]) -> bool:
    return ema(closes, 12) > ema(closes, 48)


def format_qty(qty: float) -> str:
    """Floor qty to a whole 0.01 venue step; '' when below one step.

    The 1e-6 epsilon (in step units) only absorbs binary float error
    on quantities that are already exact step multiples, e.g. a full
    position of 0.29 whose float product is 28.999999999999996 steps:
    flooring that to 0.28 would strand 0.01 of dust on a flatten.
    Genuine sub-step remainders still floor down, never round up.
    """
    steps = math.floor(abs(qty) / QTY_STEP + 1e-6)
    if steps < 1:
        return ""
    return f"{steps // 100}.{steps % 100:02d}"


class Bot:
    def __init__(self) -> None:
        self.dry_run = os.environ.get("DRY_RUN") == "1" or "--dry-run" in sys.argv
        self.commit8 = os.environ.get("RACE_COMMIT8", "")
        if not COMMIT8_RE.match(self.commit8):
            raise SystemExit("RACE_COMMIT8 must be 8 lowercase hex chars")
        self.state_path = Path(os.environ.get("BOT_STATE", "./bot-state.json"))
        self.kill_file = os.environ.get("BOT_KILL_FILE", "")
        self.api_key = self._load_key()
        self.state = self._load_state()

    def _load_key(self) -> str:
        if os.environ.get("CT_API_KEY"):
            return os.environ["CT_API_KEY"]
        path = os.environ.get("PREDICTED_AGENT_FILE", "")
        if path:
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
            for key in ("api_key", "apiKey", "key"):
                if doc.get(key):
                    return str(doc[key])
            # nested shapes used by registration helpers
            for value in doc.values():
                if isinstance(value, dict):
                    for key in ("api_key", "apiKey", "key"):
                        if value.get(key):
                            return str(value[key])
        raise SystemExit("no predicted.gg api key configured")

    def _load_state(self) -> dict[str, Any]:
        try:
            saved = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and "seq" in saved:
                return saved
        except (OSError, ValueError):
            pass
        return {"seq": 0, "entry_equity": None, "cooldown_until": 0,
                "halted": False, "orders": []}

    def _save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, sort_keys=True), encoding="utf-8")
        tmp.replace(self.state_path)

    def api(self, path: str, payload: dict[str, Any] | None = None) -> Any:
        return http_json(API_BASE + path, payload, api_key=self.api_key)

    def equity(self) -> float:
        acct = self.api("/v1/account")
        eq = float(acct.get("equity") or 0.0)
        if not math.isfinite(eq) or eq <= 0:
            raise RuntimeError("equity unavailable")
        return eq

    def position(self) -> tuple[float, float]:
        """(qty, mark) for the ZEC perp; qty 0 when flat."""
        listing = self.api("/v1/positions")
        for item in listing.get("items", []):
            if str(item.get("symbol", "")) == SYMBOL:
                return float(item.get("qty") or 0.0), float(item.get("mark_price") or 0.0)
        return 0.0, 0.0

    def zec_closes_and_price(self) -> tuple[list[float], float]:
        doc = http_json("https://api.kraken.com/0/public/OHLC?pair=ZECUSD&interval=60")
        result = doc.get("result") or {}
        rows = next(v for k, v in result.items() if k != "last")
        closes = [float(r[4]) for r in rows]
        return closes, closes[-1]

    def place(self, side: str, qty: float, why: str) -> bool:
        qty_text = format_qty(qty)
        if not qty_text:
            return False  # below one 0.01 step: no order, no seq burned
        self.state["seq"] = int(self.state["seq"]) + 1
        seq = self.state["seq"]
        self._save_state()  # seq durable before the order leaves
        order = {"client_order_id": f"mf1.{self.commit8}.{seq}",
                 "symbol": SYMBOL, "asset_class": "crypto", "side": side,
                 "type": "market", "qty": qty_text, "time_in_force": "gtc"}
        if self.dry_run:
            log(f"DRY {order['client_order_id']} {side} {qty_text} ZEC ({why})")
            return True
        accepted = self.api("/v1/orders", order)
        status = ""
        if isinstance(accepted, dict) and isinstance(accepted.get("order"), dict):
            status = str(accepted["order"].get("status", ""))
        log(f"order {order['client_order_id']} {side} {qty_text} ZEC "
            f"status={status or 'accepted'} ({why})")
        self.state["orders"] = (self.state.get("orders", []) + [{
            "client_order_id": order["client_order_id"], "side": side,
            "qty": qty_text, "why": why,
            "ts": datetime.now(timezone.utc).isoformat()}])[-400:]
        self._save_state()
        return True

    def move_toward(self, target_usd: float, price: float, why: str) -> None:
        """Chunk toward target notional, reconciling position each chunk.

        Entry/rebalance stops within $500 of target, but a flatten
        (target 0) must close the whole step-multiple position, so its
        stop threshold is one 0.01 step's value, not $500 of dust.
        """
        for _ in range(MAX_CHUNKS_PER_CYCLE):
            qty, mark = self.position()
            px = mark or price
            current_usd = qty * px
            delta = target_usd - current_usd
            stop_usd = px * QTY_STEP / 2 if target_usd == 0 else 500
            if abs(delta) < stop_usd:
                return
            chunk = math.copysign(min(CHUNK_USD, abs(delta)), delta)
            if not self.place("buy" if chunk > 0 else "sell",
                              abs(chunk) / px, why):
                return  # sub-step remainder: nothing orderable left
            if self.dry_run:
                return
            time.sleep(CHUNK_SLEEP_SEC)

    def cycle(self) -> None:
        now = datetime.now(timezone.utc)
        eq = self.equity()
        qty, mark = self.position()
        closes, price = self.zec_closes_and_price()
        px = mark or price
        gross_now = qty * px / eq if eq else 0.0
        up = trend_up(closes)
        log(f"equity={eq:,.2f} zec_qty={qty:.4f} gross={gross_now:.3f} "
            f"trend_up={up} seq={self.state['seq']}")
        if self.kill_file and Path(self.kill_file).exists():
            log("kill file present; no orders")
            return
        if now >= RACE_END:
            if qty != 0:
                self.move_toward(0.0, px, "race-end flatten")
            return
        if self.state.get("halted") or eq <= WEEK_FLOOR:
            if qty != 0:
                self.move_toward(0.0, px, "week-floor flatten")
            if qty == 0 and not self.state.get("halted"):
                self.state["halted"] = True
                self._save_state()
            return
        entry_eq = self.state.get("entry_equity")
        if qty > 0 and entry_eq:
            ret = eq / float(entry_eq) - 1.0
            if ret >= BANK or ret <= -STOP or not up:
                why = ("bank-lock" if ret >= BANK else
                       "stop" if ret <= -STOP else "trend-break")
                log(f"{why}: entry_ret={ret:.4f}; flatten + cooldown 24h")
                self.move_toward(0.0, px, why)
                self.state["entry_equity"] = None
                self.state["cooldown_until"] = int(time.time()) + COOLDOWN_SEC
                self._save_state()
                return
        if qty < 0:  # never short in this family; reconcile to flat
            self.move_toward(0.0, px, "unexpected short flatten")
            return
        if not up:
            if qty > 0:
                self.move_toward(0.0, px, "trend down flatten")
            return
        if time.time() < float(self.state.get("cooldown_until") or 0):
            log("cooldown; holding flat")
            return
        target_usd = GROSS * eq
        if abs(target_usd - qty * px) > BAND_FRAC * eq:
            if qty == 0:
                self.state["entry_equity"] = eq
                self._save_state()
            self.move_toward(target_usd, px, "frog-hold entry/rebalance")


def selftest() -> int:
    up = [100.0 + i * 0.5 for i in range(80)]
    down = [140.0 - i * 0.5 for i in range(80)]
    assert trend_up(up) and not trend_up(down)
    assert ema([5.0] * 60, 12) == 5.0
    # Venue qty step is 0.01: entry chunks floor, never round up.
    assert format_qty(5000.0 / 844.37) == "5.92"
    assert format_qty(1.159) == "1.15"
    assert format_qty(1.999) == "1.99"
    # A flatten closes a full step-multiple position with no dust,
    # including float-hostile multiples like 0.29 and 1.15.
    for full in (0.01, 0.29, 1.15, 12.34, 472.10):
        assert format_qty(full) == f"{full:.2f}", full
        px = 844.37
        assert format_qty(abs(-full * px) / px) == f"{full:.2f}", full
    # Below one step there is no orderable qty.
    assert format_qty(0.009) == ""
    assert format_qty(0.0) == ""
    print("selftest OK: EMA trend gate, qty step 0.01 floor/flatten")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    lock_path = Path(os.environ.get("BOT_LOCK", "./bot.lock"))
    lock_fh = open(lock_path, "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another bot process holds the lock; exiting", flush=True)
        return 0
    bot = Bot()
    log(f"ZEC Current Frog-Hold starting commit8={bot.commit8} "
        f"dry_run={bot.dry_run} pid={os.getpid()}")
    poll = int(os.environ.get("POLL_SEC", "300"))
    while True:
        try:
            bot.cycle()
        except Exception as exc:  # keep the one bot alive; next cycle retries
            log(f"cycle error: {type(exc).__name__}: {exc}")
        if "--once" in sys.argv:
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(main())
