# Dataset schema (schema_version 1)

Source of truth: `backend/kqt/storage/schema.py`. The default store is SQLite in WAL mode at `data/kqt.db`.
Setting `KQT_DATABASE_URL` switches to Postgres.

Conventions:
- `*_ts_ms` columns are UTC epoch milliseconds.
- Prices, money and counts are exact decimal **strings**, as Kalshi publishes them (`"0.5600"`, `"12.00"`).
- `simulated` separates paper events from real ones. Real execution records only exist from Stage 3.
- Missing data is never back-filled or fabricated. Gaps appear as gaps, plus `feed_events` rows.

| Table | Key | Contents | Writer |
|---|---|---|---|
| `markets` | ticker | metadata, strikes, close time, `rules_primary`, rule-verification flag, benchmark index, status, result, raw JSON | discovery, settlement |
| `book_snapshots` | id | full L2 books. `source` is one of: `ws_snapshot` (exchange snapshot with sid/seq/clock), `rest` (REST poll fallback), `periodic` (local anchor every 5 min, changed books only) | WS, REST fallback |
| `book_deltas` | id | every `orderbook_delta`: sid, seq, clock, side, price, delta, exchange ts, receive ts | WS |
| `trades` | trade_id | public trades: yes/no price, count, taker side, exchange ts | WS |
| `benchmark_ticks` | (index_id, source_ts_ms) | official CF RTI values, the CF trailing 60 s average and its window size, send/receive ts | WS `cfbenchmarks_value`, CF history warm start |
| `reference_ticks` | id | Coinbase prices, sampled once per second per asset. **Reference only** | Coinbase WS |
| `features` | id | per-asset volatility estimates (realized/EWMA/GARCH/tod), momentum features, implied vol | vol worker (60 s) |
| `strategy_outputs` | id | Strategy A probabilities, ensemble members, window state; Strategy C opportunities | signal loop |
| `decisions` | id | unified decision-engine output (TRADE / NO_TRADE, both side evaluations, reasons). Written when the action, side or primary reason changes; an unchanged TRADE is re-recorded every 5 s and an unchanged NO_TRADE every 5 min | signal loop |
| `news` | id = sha256(canonical URL) | title, URL, source, published/fetched ts, time-verified flag, assets, category, significance, simhash | news worker |
| `settlements` | ticker | Kalshi result and expiration value, plus our own 60 s average estimate | settlement worker |
| `paper_orders` / `paper_fills` / `paper_positions` | — | simulated execution (all `simulated=True`) | paper engine |
| `notifications` | id | every delivered notification, its channels and dedupe key | notifier |
| `audit_log` | id | startup, kill-switch changes, market lifecycle events | service |
| `config_versions` | hash | snapshot of the non-secret config at each start | service |
| `feed_events` | id | feed up/down transitions, seq gaps | service |

## Integrity checks (`GET /api/integrity`)
- Row counts per table.
- Benchmark gaps longer than 5 s over the last 6 h, per index.
- Orphan paper fills (fills with no matching order).
- All paper orders flagged simulated.
- Duplicate delta (sid, seq) pairs.

## Replay
`kqt.storage.replay.book_at(engine, ticker, ts_ms)` rebuilds a book from the last snapshot plus the deltas after
it. If continuity can't be established it flags `complete=False` instead of filling the gap.
