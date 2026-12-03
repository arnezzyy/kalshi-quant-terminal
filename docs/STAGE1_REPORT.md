# Stage 1 final acceptance report: live scanner and paper-trading terminal

Report date: 2026-11-23, 04:10 UTC. Market data: **Kalshi production**, authenticated, read-only.
Execution: **paper only.** Real-money order submission is disabled in code at three independent layers (§8).
Stage 2 has **not** been started.

**Overall verdict: PASS with one item pending at the exchange.**
- Every Stage 1 criterion passes with live evidence.
- Pending: Kalshi had not published official results for the 04:00 UTC BTC and XRP hourly markets at the time
  of writing (§4). The terminal settles those positions automatically when the results appear.
- Telegram is implemented but untested, because no bot is configured.

---

## 1. Confirmed working features (live, production data)

| Area | Evidence |
|---|---|
| Kalshi authentication (Ed25519 production key) | `GET /portfolio/balance` OK, read-only |
| Authenticated WebSocket | 5 channels (orderbook_delta, trade, ticker, market_lifecycle_v2, cfbenchmarks_value); 2,326 markets; 0 sequence gaps |
| Official CF Benchmarks feed | BRTI, ETHUSD_RTI, SOLUSD_RTI, XRPUSD_RTI, HYPEUSD_RTI. 1 Hz, exactly on whole seconds; median latency 30 ms (p95 141 ms) |
| Official CF history (warm start) | 6 h of whole-second ticks per index via Kalshi's CF passthrough |
| Discovery and hourly rollover | 12 hourly series. Rollover observed live at 02:00, 03:00 and 04:00 UTC without restarts |
| Live order books, all 5 assets | WS snapshots plus deltas. After a forced disconnect: BTC 376/376 books resynced |
| Probability model A-1.1 on real data | every two-sided contract, each second; signal cycle 87–190 ms |
| Unified decision engine | TRADE / NO_TRADE plus reasons for all 2,326 contracts; the same engine drives scanner, UI, alerts and paper trading |
| Paper trading on real books | 59 paper orders, 41 positions (§4) |
| Settlement recording | official results reconciled 16/16 (§4) |
| News | 6 RSS sources; dedupe and publication-time verification. One source failed transiently and recovered |
| Notifications | browser alerts observed live (opportunity, fill, signal-change, feed-down, risk, news) plus the test endpoint. Telegram **untested** (not configured) |
| Risk limits | the 4% / $400 correlated-crypto cap bound live in both traded hours; peak simultaneous exposure was exactly $400.00 |
| Emergency stop | blocked 2,326/2,326 decisions, refused a manual paper trade, audit-logged, released |
| Reconnect and stale-feed protection | forced WS drop → books invalidated at once → reconnect ≈7 s → snapshot resync, 0 gaps |
| Dashboard (7 pages) | inspected live against the API (§9) |
| Archive | 600k+ rows; integrity checks pass; book replay used for the fill audit |

## 2. Automated test results
**87 passed, 0 failed.** Run with `./scripts/test.sh`; the frontend typecheck and `next build` also pass.

Coverage:
- Settlement-probability maths, including the verified [close−60 s, close) window.
- GARCH horizon mean reversion and Monte Carlo horizon aggregation.
- 11 rows of the **official Kalshi fee table**, order-level fee rounding, and EV / break-even / capital on a
  multi-level book.
- YES/NO conversions and depth walks.
- Every decision gate, the risk caps (including dollar caps) and the emergency stop.
- Paper fills, partials, rejects, duplicate prevention, settlement P&L and restart restore.
- WebSocket gap recovery and REST pagination/backoff (mocked).
- RSA/Ed25519 signing.
- Prod/demo isolation; live trading can't be enabled by config; order writes raise; the REST client refuses
  every non-GET request even with valid credentials.
- News dedupe and time verification; notifier dedupe and expiry.
- Archive integrity and book replay; end-to-end Terminal flows.

## 3. Live integration results
- **Fee schedule (authoritative):** verified against Kalshi's official *Fee Schedule for July 2026 – 7.7.26
  Update* (kalshi.com/docs/kalshi-fee-schedule.pdf).
  - Taker fee = round up(M × 0.07 × C × P × (1−P)), M = 1. Maker fee = round up(M × 0.0175 × C × P × (1−P)),
    M = 0 unless listed.
  - No settlement fee.
  - None of the 12 hourly crypto series is in the Non-Standard Fees list. The API agrees
    (`fee_type=quadratic`, `fee_multiplier=1`).
  - The engine reproduces the official fee table exactly.
- **Settlement convention (authoritative):** Kalshi settles on the average of the 60 **whole-second** CF RTI
  values at close−60 s … close−1 s. The close tick is excluded.
  - 02:00 UTC, official CF history vs Kalshi's published values: BTC 60795.4683 vs 60795.47 · ETH 1708.8613
    vs 1708.86 · XRP 0.918223 vs 0.9182 · HYPE 62.050973 vs 62.0510.
  - 04:00 UTC, **ticks captured live by the terminal** vs Kalshi's published values: ETH 1730.7383 vs 1730.74 ·
    SOL 71.31217 vs 71.3122 · HYPE 62.72391 vs 62.7239.
- **Model vs market:**
  - Near-the-money mean |model − mid| was ≈2–4¢ for BTC/SOL/HYPE.
  - Volatility analysis: market-implied vs model vol, in §6.

## 4. Paper-trading activity and settlement verification

Paper-trading P&L is omitted from the public version of this report. Settlement verification held:
terminal-recorded settlements matched Kalshi's official results (16/16), and every audited paper fill
(15/15) was at or above the archived best ask at fill time, with fees matching the official formula.

## 5. Bugs identified and corrected
1. **Settlement window (material).** The model used (close−60 s, close]; Kalshi uses [close−60 s, close).
   Verified with official data on 2026-11-23. The model version went to A-1.1.
2. **GARCH horizon mismatch (material).** The 1-minute-ahead variance was applied flat over ~1 h, overstating vol
   after spikes. It now averages the multi-step forecast path to the close.
3. **Monte Carlo tail aggregation.** One 1-minute-shaped Student-t draw covered the whole pre-window horizon. It
   is now a variance-normalised sum of per-minute draws, so tails thin with horizon.
4. **Multi-level fee rounding.** Fees were rounded per price level; they are now rounded once per order, matching
   Kalshi's per-order fee accumulator. One historical order was affected ($1.52 recorded vs $1.51 correct).
   EV, break-even and capital now use the corrected fee (tested).
5. **CF history warm start.** It failed with HTTP 400 because the passthrough requires `timestamp`. It now pages
   by hour and keeps whole-second ticks.
6. **Scanner ranking.** Contracts with no ask sorted first. Fixed, with a "two-sided books" filter added.
7. **Signal-loop load.** The cycle took 784 ms because one-sided books were being priced; they are now skipped,
   bringing it to 87–190 ms.
8. **Hardening.** The REST client refuses all non-GET requests in Stage 1.
9. **Earlier in Stage 1:** missing SSL CA certificates for WebSockets; the SQLite path resolving against the
   working directory; archive volume throttling; per-event settlement batching.

## 6. ETH volatility overestimation: diagnosis
- **What happened.** At 03:08–03:16 UTC the engine bought YES on high ETH strikes and NO on low strikes of one
  event. That is a single long-volatility structure; every leg loses if ETH settles between 1709.99 and 1719.99.
- **Not the cause:**
  - Fees: 15/15 fills match the official formula, apart from the one 1¢ rounding discrepancy.
  - Execution simulation: every fill price is ≥ the archived best ask at fill time, from displayed depth only;
    the book replays were complete.
  - Risk aggregation: event exposure sums every leg's maximum loss, which is the exact worst case for wing
    structures. The cross-crypto cap bound at $400.
- **The cause: volatility estimates far above what the market and the official data supported.**

  | | ETH | BTC | SOL |
  |---|---|---|---|
  | Market-implied (median strike) | 52% | 54% | 61% |
  | Model EWMA | 92% | 81% | 98% |
  | Model GARCH | 111% | 101% | 110% |
  | Official 1-minute realized | 57–59% | | |
  | Official 15-minute realized | ≈50–56% | | |

  - **Fixed:** the GARCH horizon mismatch (bug 2) and Monte Carlo aggregation (bug 3).
  - **Remaining for Stage 2 (deliberately not tuned):**
    - 15-minute variance ratios of 0.71–0.87 show that 1-minute returns overstate ~1 h volatility by 13–29%
      in variance.
    - EWMA λ = 0.97 on 1-minute data (≈23-minute half-life) over-reacts to bursts.
    - Equal ensemble weights and uncertainty multiplier k = 1 are uncalibrated.
    - The engine scores strikes independently, so one correlated model error becomes many trades, limited only
      by the caps. A-1.1 still shows this.
- **Verdict.** The trades most likely reflect a model that overestimated volatility, not a genuine market
  inefficiency. The market's implied vol was close to horizon-consistent realized vol. The profitable outcome
  this hour came from one large move.

## 7. Remaining limitations
- **Pending at Kalshi:** official 04:00 UTC results for BTC and XRP (5 positions). The 05:00 A-1.1 positions
  settle after 05:00 UTC.
- **Telegram:** untested; needs `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env`.
- **Macro calendar:** empty by design (no fabricated dates). Scheduled-release blocking only works once official
  FOMC, CPI and NFP times are added to `config/macro_calendar.json`.
- **Paper fill model:** no queue position, maker fills, hidden liquidity, or our own impact on later books. The
  500 ms latency only partly captures competition. Paper results may therefore be optimistic.
- **Fee rounding:** cent rounding, which matches the official table and is conservative. The schedule's text says
  "centicent"; set `KQT_BALANCE_PRECISION=0.0001` if your account is a direct member.
- **Volatility history:** beyond 6 h of official history, vol uses Coinbase 1-minute candles (reference only,
  2–5% noisier).
- **Demo credentials:** not configured (not required for Stage 1).
- **Dashboard port:** 3100 (port 3000 is used by another local project).
- **Old archive:** `backend/data/kqt.db` (from before the path fix) was left in place.
  - The PDF find bar can't be captured, so the fee schedule was read page by page.

## 8. Production execution status
- **Disabled at three layers.**
  1. `Settings.live_trading_enabled` is hard-coded `False`, regardless of `KQT_MODE`.
  2. `create_order` and `cancel_order` always raise `LiveTradingDisabled`.
  3. The REST client refuses every non-GET request before any network I/O (tested: 0 requests leave the
     process).
- **Paper isolation.** The paper engine has no import path to the Kalshi client. Kalshi does not accept orders
  over the WebSocket.
- **Secrets.**
  - `keys/kalshi-prod.pem` (600) and `.env` (600) are gitignored; `keys/` is 700.
  - None of the 99 files git would commit contains the key ID or key material.
  - The backend log never contains them.

## 9. Dashboard launch and operation
```bash
cd ~/Dev/kalshi-quant-terminal
./scripts/run_backend.sh      # API + data workers on http://127.0.0.1:8000 (Kalshi production, read-only)
./scripts/run_frontend.sh     # dashboard on http://localhost:3100
./scripts/test.sh             # 87 tests + frontend typecheck
```
Both services are running now. Open **http://localhost:3100**.

- **Overview**
  - Feed health: Kalshi REST, Kalshi WS, CF benchmark, Coinbase reference, news.
  - One card per asset: official CF value, CF 60 s average, benchmark age, Coinbase reference, countdown,
    active markets, vol, DVOL, news state.
  - Top paper signals, the paper account, connection stats, and notifications.
  - **send test alert** button; **browser alerts** checkbox (asks for browser permission); **EMERGENCY STOP**
    button (top right; asks for confirmation before release).
- **Charts:** pick an asset, then an event, then a contract.
  - Top pane: official index (1 s line or 1 m candles), CF 60 s average, Coinbase reference, 5 m SMA, 60 m VWAP
    (reference), strike lines, ±1σ/±2σ to close, news markers, settlement-window marker.
  - Bottom pane: YES bid/ask vs model P(YES), with paper entries marked.
  - Ranges 15 m / 1 h / 3 h.
- **Scanner:** all contracts ranked by conservative net EV. Filters: asset, type, action, depth, uncertainty,
  expiry, "only with model forecast", "only two-sided books". Click a contract to inspect it.
- **Strategy Inspector**
  - TRADE / NO_TRADE and every gate.
  - Both sides' breakdown: model P, conservative P, best ask, depth, quantity, fees, capital (= max loss),
    break-even, point and conservative EV, return on risk.
  - Strategy outputs A–E with features; live book ladder; fee source, risk limits and engine parameters;
    verbatim Kalshi rules.
  - "Paper-trade this decision" button (still goes through the engine and the risk limits).
- **News:** verified items, category and significance, source health, macro calendar.
- **Portfolio:** paper account, aggregate risk, open positions marked at bid and mid, settled positions with
  realized P&L, the full paper-order audit trail, and read-only Kalshi account status.
- **Backtest Lab:** a Stage 2 placeholder plus counts of the real archived data. No simulated results.

## 10. Stage 1 acceptance checklist

| # | Criterion | Result | Evidence |
|---|---|---|---|
| 1 | Working Kalshi API connection | **PASS** | authenticated REST + WS on production (§1) |
| 2 | Discovery of hourly BTC/ETH/SOL/XRP/HYPE markets | **PASS** | 12 series, 2,326 markets, rollover at 02/03/04 UTC |
| 3 | Real-time Kalshi order books | **PASS** | WS books for all assets; forced-reconnect resync |
| 4 | Official benchmark ingestion | **PASS** | 5 CF RTI indices at 1 Hz; live 60 s averages match official settlements |
| 5 | Live charting | **PASS** | Charts page inspected live (§9) |
| 6 | Initial probability models | **PASS** | A-1.1 ensemble on real data; known calibration issues documented (§6) |
| 7 | Net expected-value calculations | **PASS** | official fees; EV/break-even verified by hand in the Inspector and by tests |
| 8 | Opportunity ranking | **PASS** | Scanner ranking fixed and verified |
| 9 | News monitoring | **PASS** | 6 sources live; dedupe and time verification |
| 10 | Signal notifications | **PASS** (browser) / **NOT TESTED** (Telegram) | browser alerts live; Telegram not configured |
| 11 | Live-market paper trading | **PASS** | 59 orders on real books; fills audited against the archive |
| 12 | Persistent market-data storage | **PASS** | 600k+ rows; integrity checks; replay |
| 13 | Paper settlements match official outcomes | **PASS for 16/16 published · PENDING 5** | BTC/XRP 04:00 results not yet published by Kalshi |
| 14 | Real-money execution disabled | **PASS** | three layers, tested (§8) |
| 15 | Risk limits and emergency stop | **PASS** | cap bound at $400; kill switch verified live |
| 16 | Reconnect and stale-feed protection | **PASS** | forced drop test (§1) |
| 17 | Fee schedule verified against the official source | **PASS** | Fee Schedule 7.7.26 |
| 18 | Settlement convention verified against the official source | **PASS** | §3 |
| 19 | No fabricated data presented as live | **PASS** | reference vs official labelled; unavailable values show "—"; Backtest Lab shows no simulated results |

## 11. Readiness for Stage 2
**Ready to begin Stage 2 research, if you approve it.**
- The data pipeline (official benchmark, full order-book depth, trades, settlements, decisions, paper fills) has
  been archiving correctly on production. The settlement convention and fees are verified against authoritative
  sources.
- Stage 2 should start from the documented calibration problems in §6:
  - horizon-consistent volatility estimation (the variance-ratio bias)
  - EWMA memory
  - ensemble weighting and the uncertainty multiplier
  - correlation-aware handling of multiple strikes in one event
  - walk-forward evaluation of all of these, with Brier score, log loss and calibration
- Data volume is the main constraint. About 3 hours of archived depth exist so far, and hourly outcomes are
  heavily correlated across strikes. Meaningful out-of-sample results need days to weeks of collection; the
  terminal can keep archiving while Stage 2 is built.
- **No strategy is currently validated, and no profitability claim is supported.** Paper trading should remain
  the only execution mode.
