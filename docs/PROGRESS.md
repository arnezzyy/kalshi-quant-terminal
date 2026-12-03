# Progress checklist

## Stage 1: live scanner and paper-trading terminal (complete, awaiting your approval)
- [x] Repo scaffold, venv, `.env.example`, `.gitignore` (keys, .env, *.pem), demo/prod config isolation
- [x] Kalshi auth (RSA-PSS / Ed25519): live with the production key, read-only
- [x] REST client: token bucket, backoff, pagination; **read-only gate refuses every non-GET request**
- [x] Discovery of the hourly BTC/ETH/SOL/XRP/HYPE series and hourly rollover (live)
- [x] Authenticated WebSocket: order books, trades, ticker, lifecycle, CF Benchmarks (live; reconnect tested)
- [x] Official CF Benchmarks ingestion (live) plus 6 h official history warm start
- [x] Settlement convention verified against official expiration values: [close−60 s, close), whole seconds
- [x] Volatility (realized / EWMA / GARCH-t horizon path / time-of-day); Strategies A-1.1, B–E; news filter F
- [x] Unified decision engine; fees verified against the official Fee Schedule 7.7.26; risk limits; emergency stop
- [x] Paper engine on live books, with fills audited against archived depth
- [x] News pipeline (6 sources live), dedupe, time verification
- [x] Notifications: browser verified live. Telegram implemented but untested (not configured)
- [x] Dashboard (7 pages) inspected live
- [x] 87 automated tests passing
- [ ] Official settlement of paper positions: see STAGE1_REPORT §4

## Stage 2 (approved plan; storage-first)
- [x] P0 storage: focus-set recording, delta netting, verified rotation to ZSTD Parquet, incremental vacuum,
      budget/free-floor guard with persisted collection levels, retention plans that need approval, Storage
      dashboard page, GuardedJob for backfills. 114 tests passing. Verification in docs/STORAGE.md.
- [x] Bug fixes found during P0: settlement tracking after restart (dashboard P&L overstated by [redacted], now
      reconciled 57/57); drop-log attribution; vacuum pragma not stepped; integer id reuse in rotation keys.
- [~] P1 historical backfill — RUNNING (background, niced, GuardedJob per day; backfills allowed at L0/L1 per
      user decision 2026-11-23). Compact design: CF per-minute bars incl. 1 s realized variance + exact settlement
      seconds (180 d); settled markets ±3 % of settlement (180 d); 1-min quote candles for the ~20 nearest strikes
      (post-cutoff ≈ 62 d). Dry-run estimate 0.265 GB; measured on a 2-day slice ≈ 0.12 GB for the full run.
      Data-quality gate on the slice: recomputed settlements = Kalshi expiration values for 84/84 complete hours per
      asset; 0 unverified rules; 0 request errors.
      Limitation: Tier Q quotes cover ≈62 days (< 90-day OOS criterion) unless extended.
- [x] P2 evaluation framework: Brier/log-loss/reliability/calibration slope/Murphy, skill vs market baseline,
      event-hour-clustered bootstrap, Diebold–Mariano (Newey–West), Holm, Hansen SPA (stationary bootstrap),
      walk-forward with embargo + 30-day lockbox, leakage assertion, experiment/strategy registry, frozen
      acceptance criteria (config/stage2_acceptance.json; evaluation refuses if changed). 13 new tests incl.
      synthetic known-answer checks (calibrated slope≈1, shuffled labels no skill, SPA no false discovery on 25
      noise strategies, false-positive rate ≈ nominal). Suite: 128 passed.
      Storage check after P2: free 29.96 GB, research archive 3 MB, live archive within policy (L1).
- [~] P1 extended to 240 days (needed so the frozen walk-forward can yield ≥ 90 OOS days; +~0.03 GB est.).
- [x] P3 code: horizon-consistent forecasters (RV 1 s/1 m/5 m/15 m, EWMA grid, GARCH-t multi-step path, HAR,
      hour-of-week seasonal), per-fold validation selection, QLIKE/MSE/bias-by-regime, DM vs realized-60m.
      Fixed a 1-minute look-ahead in decision timing (decision bars now close AT the decision time).
- [x] P4 code: point-in-time outcome & Tier Q market panels (leakage-asserted), market calibration
      (favourite–longshot), out-of-sample stacking test for information beyond the price (clustered CI on c),
      winner's-curse selection test at the ask after official fees, implied-vs-model σ.
- [x] P5 code: Tier Q backtest reusing live decide()/FeeModel/RiskManager, next-minute fills, volume-capped size.
- [x] P6 code: event-level selector (payoff matrix, per-contract robustness across a σ band, CVaR & vol-sensitivity
      caps) — rejects pure volatility bets even when they could piggyback on a genuine edge (test).
- [x] P7 code: momentum/mean-reversion incremental tests, FOMC event study (14 official dates parsed from
      federalreserve.gov; CPI/NFP blocked by bls.gov 403 → needs official dates from you), cross-strike verticals,
      top-of-book microstructure (own archive).
- [x] P8: registry statuses + shadow mode in the live terminal (config/shadow_models.json; logged as A2_shadow,
      never trades — tested). Ranking by lower CI bound of OOS P&L.
- [x] P9: Research dashboard page (validated vs experimental segregated; tier/simulated banners) + /api/research/summary.
- Bugs found & fixed in this block: operator-precedence bug in the NO-side selection rule; vectorised-pricing
  subset broadcasting; Parquet schema drift (all-null columns); forward-filled minutes biasing the event study;
  control windows overlapping events; empty-fold and degenerate-calibration crashes.
- Suite: 150 passed. Storage after this block: free 29.90 GB, archive 0.78 GB (L1), research 6.9 MB.
- **Incident 2026-11-23 09:45–22:07 UTC (found on resume):** live discovery failed with HTTP 429 for ~12 h, so no
  new hourly contracts, signals or paper trades in that window. Root cause (Stage 1 bug): every
  `market_lifecycle_v2` "created" message spawned a full discovery task (~200 per hourly rollover) → request storm;
  with the two backfills sharing the account's rate budget, 429s became persistent. The Kalshi backfill also
  crashed on 429 (716/≈2,400 series-days; no partial parts). Fixes: single-flight coalesced discovery (≥10 s apart),
  per-series failure isolation (a failed series never drops its markets), live REST budget 15→8 rps, WS keepalive
  timeout 10→30 s, backfills now live-first (wait while the terminal's REST health fails), 429-tolerant (cool-down
  instead of crash), lower rates (Kalshi 3 rps, CF 0.8 rps), and market listing per series-day (≈5× fewer
  requests). Regression tests added; suite 153 passed.
- Storage after 15 h unattended (measured): archive 0.48 GB (L1), ≈175 MB/day growth, SQLite 0.107 GB, free disk
  26.85 GB (−3.1 GB from other activity on the Mac; this project totals 1.64 GB).
- Data-quality gate (partial backfill): recomputed settlement = Kalshi expiration value for 4,179/4,179 complete
  BTC hours and 4,177/4,177 ETH hours.
- Resume fixes (2026-11-23 22:20–22:45 UTC): (1) TokenBucket deadlock for rates < 1/s (capacity < 1 token) —
  CF backfill hung; capacity now ≥ 1 token (test). (2) `/historical/markets` IGNORES min/max_close_ts (it streamed
  the whole series — a runaway pagination); archived days now query each hourly event by its deterministic ticker
  (SERIES-YYMONDDHH in New York time; test), live days use the time-filtered live endpoint (verified), with a hard
  page cap. (3) `/events` listing removed from the backfill entirely. (4) Progress logging with 429/wait counters.
  Result: CF ≈2.5 min/day, Kalshi ≈8 s/series-day, 0 HTTP 429 so far, live terminal healthy. Suite: 155 passed.
- 2026-11-24 ~03:10 UTC: preliminary BTC pipeline check on real data surfaced (a) a DuckDB reserved-word bug,
  (b) "database is locked" — research registry + backfill state + live terminal shared one SQLite file; both
  backfills crashed (no data lost: parts are atomic and recorded). Fix: research & backfill bookkeeping moved to
  data/research.db (3,913 rows migrated: 2,397 backfill parts + 1,515 logged variants), busy_timeout 5→30 s.
- Added (not dependent on the full dataset): Tier D execution realism (markouts of real paper fills; actual fill
  vs Tier Q assumption) feeding criterion B8; full acceptance mapping with real evidence for B2–B9; per-fold P&L,
  traded-subset calibration and realized-edge CI in backtest summaries; cross-asset correlation + joint simulation
  + portfolio CVaR (P6); Research dashboard panels (data-quality gate, execution realism, per-criterion acceptance);
  report generator + Stage 2 report skeleton (methods final). Suite: 160 passed.
- Free disk fell 27.9 → 22.4 GB between 23:33 and 03:09 UTC from activity OUTSIDE this project (project total
  1.79 GB; archive 0.55 GB). Guard escalates to MINIMAL below 18 GB free, SAFE_DEGRADED below 15 GB.
- Preliminary BTC (not a result): data-quality gate 4,999/4,999 BTC and 4,997/4,997 ETH hours match Kalshi.
- 2026-11-24 ~18:50 UTC fixes: (1) backfill outer retry (`_with_backoff`) now also absorbs httpx transport errors
  (DNS blips, resets, timeouts) and 5xx with 15→120 s cool-downs; exhaustion raises KalshiAPIError (cf_day records
  per hour) instead of crashing the run. (2) `evaluate_acceptance`: a criterion whose evidence is missing/None/NaN (e.g. uncomputable bootstrap CI)
  is INSUFFICIENT-DATA (with a `missing` list) instead of raising TypeError; real values still PASS/FAIL. Suite: 162 passed.
  BTC/ETH/SOL research re-run completes (report stage2_20261124_1853.json). Tier Q has 20–22 pre-lockbox quote days
  < 24 needed for one 14/3/7 fold → 0 exploratory folds → every strategy INSUFFICIENT-DATA (data limit, not a bug).
- [x] P1 backfill complete (Kalshi 2026-11-25 01:50 UTC: 121,560 markets, 1.64 M candles, 0 errors) → full research
  run stage2_20261124_2055.json → P10 report docs/STAGE2_REPORT.md (+ auto-generated docs/STAGE2_RESULTS.md).
  Pipeline fixes: B9 cvar_ok was hard-coded True (now not evaluated → INSUFFICIENT-DATA), B6 fold share no longer
  coerced to 0, raw-model Tier Q backtest un-masked, P6 cross-asset wired in, ranking + indicative column. Suite 163.
- **Stage 2 COMPLETE — awaiting user review/approval.** Verdict: 0/15 strategies validated (all INSUFFICIENT-DATA;
  Tier Q 20–29 quote days); raw-model winner's curse significant on 4/5 assets; raw backtests −$1,732 / 2,444 trades;
  SPA p = 0.295. Frozen criteria unchanged.
## Application milestone (2026-11-25) — workstation, alerts, paper analytics, X1 infrastructure
Approved by the user ("final application development master prompt"); Stage 3 NOT started, real money disabled.
- [x] A: health verified; ticker-history leak fixed and extended to all per-ticker caches and Monte-Carlo samples.
- [x] B: Overview, Scanner (16 fields, tiers, gates, cautions), Inspector (gates, warnings, historical reliability),
  Charts (EMA, momentum, imbalance, model−market, signal/event markers, probability ladder).
- [x] C: alert engine (tiers, presets, cooldown, material change, event grouping, hourly cap, quiet hours, debounce,
  invalidation grace), Telegram/Discord/browser/in-app channels, Settings with 0600 local secrets, alert history.
- [x] D: per-asset market conditions (observations only), cross-asset correlation, market-move/stale alerts.
- [x] E: paper analytics (equity, drawdown, attribution, order lifecycle, exposure) — reconciles with the paper ledger.
- [x] F: hypothesis registry (drafts), single-use lockbox guard (DB-enforced, sealed), NO-TRADE gate, criteria
  versioning (v1 unchanged), quote age in panels, nightly incremental backfill, Research page panels.
- [x] G: 190 tests pass; all pages verified in Chrome on live data; live alert demo found and fixed a flicker-spam bug
  (47 alerts/40 s → 7/120 s). Telegram real delivery awaits the user's bot token (only the user can create it).
- Memory verification (live): 6 h run before the fix plateaued at ~1.1 GB (peak 1.5 GB; price_hist appended every
  cycle for ~2,300 markets). After 8fc2502 (change-only history, flow-tracker horizon eviction), a 3 h run held
  ~250–280 MB (vs ~1,000 MB at 1 h before), latency median 3 ms / p99 39 ms / max 75 ms, 0 failed checks, 0 errors.
  Residual +4 MB/h over 3 h is within noise — keep watching.
- 2026-11-26 08:00 UTC: Kalshi weekly Thursday maintenance (trading_active=false, no events). Handled cleanly; the
  dashboard now says "Kalshi exchange closed".
- Paper A-1.1 control: −[redacted] again after the 00:00 UTC reset (realized −[redacted], 337 settled, PF 0.75); blocked by
  the daily loss limit — consistent with Stage 2's finding that the raw model has no executable edge.
- Defects found during verification and fixed: News shape crash on Overview; watchlist text hid the real blocker
  (daily loss limit); non-executable EV shown green; refused lockbox attempts rolled back (now logged); concurrent
  lockbox opening race (unique index); v1 freeze_criteria semantics briefly changed (restored, separate v2 method).
- Paper account today hit its daily loss limit (−[redacted] ≥ $200): entries blocked until 00:00 UTC (shown in UI).

## Daily operation (2026-11-27)
- Telegram configured by the user through Settings (token only in data/secrets.json, 0600); real test delivered.
- Telegram command bot (/top /status /alerts /sensitivity /watchlist /mute /unmute /help), configured chat only.
- A-1.1 automatic paper entries PAUSED by the user (realized −[redacted] + −[redacted] on 11-27 before the pause);
  predictions continue and would-be entries are recorded as `A1.1_paused_entry`.
- Alerts: reasoned NO LONGER VALID, new EXPIRED kind, experimental alerts carry the live track record. 195 tests.
- Long-run memory check: backend up 36.7 h at 333 MB before this deploy (fix 8fc2502 holds).

## Telegram trading alerts (2026-11-28)
- Alerts decoupled from paper execution: the execution decision (real risk manager, loss limit unchanged) alone
  authorizes paper orders. The analysis decision (account-state gates removed) drives alerts, /top and the
  `A1.1_unexecuted_signal` records. Proven by simulated-event tests (loss limit reached → EXPERIMENTAL alert sent
  stating "Blocked", no paper order, manual trade refused; stale data not masked).
- Official Kalshi event links: pattern verified in a real browser for all five assets (9 series). The API has no URL
  field; kalshi.com bot protection blocks scripted checks.
- Confidence (HIGH/MEDIUM/LOW/INSUFFICIENT DATA, always UNVALIDATED, capped by the out-of-sample record), plain-English
  explanations, the detailed alert layout, the explicit WATCHLIST / NOT EXECUTABLE variant, /why, /frequency and a
  sectioned /status.
- Real Telegram format test sent from live data (KXETH-26NOV2721-B1662, EXPERIMENTAL NO, LOW — UNVALIDATED).
- Fixed: test terminals were writing the live data/settings.json (same value as the user's choice; now isolated).
- 205 tests pass.

## High-selectivity Telegram alerts (2026-11-28)
- Strict preset is now the default. Telegram is the only push channel: top opportunities plus critical warnings only.
- One alert per settlement outcome, best-ranked first, at most 3 per hour, 30-minute cooldown.
- Strict mode requires out-of-sample evidence for the asset (XRP and HYPE today).
- TOP OPPORTUNITY layout, /best, /confidence, and the alert_screen research record.
- Live check: 20 candidates screened, 0 qualified, nothing pushed. Labelled format tests were delivered.
- Display times are US Eastern. The paper daily loss limit is user-adjustable.
- The user re-enabled A-1.1 auto entries. Realized P&L −[redacted] over 391 settled.
- 214 tests pass.

## Stage 3: not started (needs your approval)
