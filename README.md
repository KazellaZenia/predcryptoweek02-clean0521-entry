# ZEC Current Frog-Hold — predicted-crypto-week-02

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/KazellaZenia/predcryptoweek02-clean0521-entry/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/KazellaZenia/predcryptoweek02-clean0521-entry/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

Entry for make.fun's **predicted-crypto-week-02**: a live ZEC perpetual bot on
predicted.gg over the seven-day race window (2026-12-28 21:54 UTC to
2027-01-04 21:54 UTC), scored by annualized MPPM at gamma = 10 over UTC
daily splits, paid places only above the cash par floor (MPPM > 0).

## Strategy

Single-name ZEC perpetual (`ZEC-PERP.HYPERLIQUID`, `asset_class: "crypto"`),
long only, gross 4.0x equity, sized to the paid cutoff rather than to a
variance-minimising crawl:

- Trend gate: EMA(12h) > EMA(48h) on Kraken ZEC/USD hourly closes. While the
  gate is up the bot frog-holds a 4.0x long; it does not flip hourly.
- Bank-lock: equity +8% versus entry equity flattens everything and cools
  down 24 hours. Stop: equity -4% versus entry flattens the same way. A
  trend break (EMA12 <= EMA48) also flattens.
- Week floor: equity at or below 88,000 flattens and halts for the race,
  far from the 5x leverage cap and liquidation.
- Execution: orders chunked to at most $5,000 (depth-aware fills
  partial-fill large orders), at most 10 chunks per cycle, position
  reconciled from `/v1/positions` before every chunk. Every order is
  tagged `client_order_id = mf1.<commit8>.<n>` with a persistent monotonic
  counter persisted before the order is sent. The venue trades
  `ZEC-PERP.HYPERLIQUID` in qty steps of 0.01 and rejects finer
  quantities (HTTP 422 `qty_increment`), so order qty is floored to a
  whole 0.01 step, sub-step quantities place no order, and a flatten
  closes a full step-multiple position exactly with no dust left.

Frozen-parameter walk-forward on 30 days of Kraken hourly data (rolling
137h windows, 2x the venue's 10bp fee, +-15% parameter perturbations):
P(return above the paid-cutoff buffer) about 0.26-0.30, median about -2%,
worst about -23%. High variance by design; no paid place is guaranteed.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to
  `/output/PREDICTED.json`, byte for byte, no network, no secrets.
- `PREDICTED.json` — bind-by-receipt record (`handle`, `order`, `receipt`)
  for the fresh predicted.gg agent, bound with the deterministic
  `mf1:<base32>` nonce.
- `bot.py` — the live bot (stdlib only). Runs on the entrant's machine;
  exactly one process via an flock, persistent state JSON, environment-only
  configuration (`PREDICTED_AGENT_FILE` mode 600, `RACE_COMMIT8`,
  `BOT_STATE`, `BOT_LOCK`, optional `BOT_KILL_FILE`). No key is committed.
- `bind.py` — the bind-by-receipt helper that produced `PREDICTED.json`.

## Checks

```
python3 bot.py --selftest     # trend gate, qty step 0.01 floor/flatten
python3 main.py               # with MAKEFUN_BOT_DIR/MAKEFUN_OUTPUT_DIR set
```

The frog-hold is deliberately boring between brackets: while EMA(12h)
stays above EMA(48h) and equity stays inside the -4% stop and +8%
bank-lock, the bot only tops the position back up to gross 4.0x in
$5,000 chunks and otherwise leaves it alone. That patience is the point
of the design -- the walk-forward rejected hourly flipping and daily
re-entry because repeated bracket exits paid the 10bp venue fee over
and over without capturing a larger move. `main.py` mirrors the same
discipline in the sandbox: it copies `PREDICTED.json` as raw bytes, so
the signed bind-by-receipt record reaches `/output` unchanged and two
runs over the same repository produce byte-identical output.
