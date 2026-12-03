# Stage 2 report: quantitative research, backtesting and strategy validation

Status: **COMPLETE — awaiting your review and approval. Stage 3 has NOT been started.**
Run: `stage2_20261124_2055.json` (2026-11-24, five assets, 240-day backfill). Full tables: `docs/STAGE2_RESULTS.md`
(auto-generated; every number below is taken from that run).

**Bottom line.** The research pipeline works end to end. **No strategy is validated.** Every strategy's frozen-criteria
verdict is **INSUFFICIENT-DATA**: Kalshi quote history (Tier Q) covers only 20–29 pre-lockbox days, while the frozen
rules need 90 out-of-sample days and 300 traded event-hours. Where evidence does exist, it points **against** a
tradable edge. The raw model's "edge" over the market is a winner's curse: it predicts +4–5¢ per contract and
realizes −1.6 to −3.0¢, significantly negative on 4 of 5 assets. Thresholds were not changed.

## 1. Question
Does any strategy identify contracts that are genuinely **underpriced**? That means outcomes occur more often
than the executable price implies, out of sample, after official fees and realistic execution, and beyond the
information already in the market price. Contracts that are merely *cheap relative to a model* don't count.

## 2. Data (no fabricated values)
- **Official CF Benchmarks RTI**, via Kalshi's passthrough. Per minute: close, high, low, and realized variance
  from 1-second returns. Per hour: the exact 60 settlement seconds.
- **Settled Kalshi hourly markets**, 10 series over 240 days: strikes, verified rules, official results and
  expiration values. Strikes within ±3% of the settlement value, or anything that traded.
- **Tier Q quotes:** 1-minute top-of-book candles for the ~20 strikes nearest settlement. Available only after
  Kalshi's 2026-09-22 historical cutoff (batch endpoint).
- **Tier D:** our own order-book archive and real paper fills since 2026-11-23.
- **Data-quality gate (completion criterion A1):** every settlement recomputed from official seconds must equal
  Kalshi's published value.

## 3. Method safeguards
- Walk-forward 60/14/14-day folds with a 1-hour embargo. A final **30-day lockbox** is not used for any
  selection.
- Every variant is logged in the registry (`data/research.db`). The **Hansen SPA** test and Holm corrections
  count every variant tried.
- Confidence intervals use bootstrap resampling **clustered by event-hour**, because strikes within one hour
  aren't independent.
- Volatility models are scored with QLIKE and Diebold–Mariano against realized-60m volatility, with bias checked
  by volatility regime.
- **Market-relative tests:**
  - market calibration (favourite–longshot)
  - out-of-sample stacking coefficient c for information beyond the price
  - winner's-curse test on the contracts actually bought, at the ask, after fees
- **Backtests** reuse the live `decide()`, `FeeModel` and `RiskManager`. They fill at the next minute's quote,
  never inside the spread, with size capped by traded volume.
- The **event-level selector** requires each contract to be profitable across a σ-uncertainty band, which rejects
  pure volatility bets. Cross-asset correlation is used for portfolio CVaR.
- **Execution realism (Tier D):** markouts of real paper fills, and actual fill prices vs the Tier Q assumption.
- **Acceptance criteria** are frozen in `config/stage2_acceptance.json` (sha256 recorded). Evaluation refuses to
  run if they change.

## 4. Operational incidents during Stage 2 (all fixed, with regression tests)
- **Storage:** growth of 1.5 GB/hour led to the P0 storage system (selective recording, delta netting, verified
  rotation to Parquet, incremental vacuum, a budget/free-space guard with persisted collection levels, and
  approval-gated retention).
- **Rate limiting:** lifecycle-triggered discovery storms plus backfills caused a 12-hour gap in live discovery
  (2026-11-23 09:45–22:07 UTC). Fixed with single-flight discovery, live-first and 429-tolerant backfills, and
  lower rates.
- **Rate-limiter deadlock** at rates below 1/s.
- **`/historical/markets` ignores time filters.** Archived days are now fetched per event ticker instead.
- **Database lock contention** between the research run, the backfills and the live database. Research and
  backfill bookkeeping now live in a separate `research.db`, and the lock-wait timeout is 30 s.

- **This session (2026-11-24):**
  - **Backfill:** a DNS blip crashed the run. Transport errors and 5xx now get long retries.
  - **Acceptance mapping:** a confidence interval with `lo=None` raised a TypeError. Missing evidence is now
    INSUFFICIENT-DATA.
  - **B9:** `cvar_ok` was **hard-coded True**, so B9 could pass with no evidence. It is now unset →
    INSUFFICIENT-DATA.
  - **B6:** "no folds" was coerced to a 0% positive-fold share (→ FAIL). It now passes through as missing.
  - **Backtests:** the raw-model backtest was filtered to zero rows by a stacking-only mask, so it now runs on all
    pre-lockbox quotes.
  - **Correlation:** the cross-asset module existed but was never called. It is now wired in.

## 5. Results

### 5.1 Implementation status (does the machinery work?) — YES
| Component | Status |
|---|---|
| Backfill | 240 days of CF index data for 5 assets; 10 Kalshi series (121,560 markets, 1.64 M candles); 0 request errors |
| Settlement check (A1) | BTC, ETH, SOL and XRP: 100% of complete windows reproduce Kalshi's value. HYPE: 76% (see 6.2) |
| Volatility, calibration, market tests, backtests, SPA, cross-asset risk, Tier D execution | all ran on real data; 163 tests pass |
| Acceptance | frozen criteria (sha recorded) applied unchanged |

**Working machinery is not evidence of profitable trading.** The evidence is in 5.2–5.6.

### 5.2 Volatility calibration (P3; 9 walk-forward folds, 8 for HYPE; enough data)
- The best forecasters, HAR with seasonality and 1-second realized variance, beat realized-60m volatility on QLIKE.
  The Diebold–Mariano test is significant for BTC (p<0.001), ETH (p=0.04) and HYPE (p<0.001), but not for SOL or
  XRP.
- **Only 1 of 140 forecaster–asset combinations (28 forecasters × 5 assets) meets the frozen bias rule** (volatility ratio 0.9–1.1 in every
  regime): ETH HAR+season. The others are biased by 10–30% in at least one regime.

### 5.3 Model probabilities vs official outcomes (P4; 112–126 out-of-sample days per asset; enough data)
- Calibration is good overall: ECE 0.002–0.007.
- The calibration slope is 0.91–0.94 (± 0.005) for BTC, ETH, SOL and XRP, so probabilities are **slightly
  over-confident**. HYPE's slope is 0.99.
- The validated volatility model improves log loss over the A-1.1 volatility model **only for HYPE** (95% CI
  [+0.0004, +0.0016]). For the other assets the CI includes 0.
- Momentum and mean-reversion features add nothing; for XRP they make log loss significantly worse.

### 5.4 Model vs Kalshi market prices (Tier Q; 20–29 pre-lockbox quote days; exploratory)
- **Market calibration:** a consistent **favourite–longshot bias** on all 5 assets. Contracts priced 3–30¢ resolve
  YES 1–7 points less often than their mid; contracts priced 70–97¢ resolve YES 1–12 points more often. These are
  mid-price numbers, not tradable edge after spread and fees.
- **Winner's curse (the key finding).** Among contracts the raw model would buy at the ask, after fees:

  | Asset | buys | event-hours | predicted edge | realized edge (95% CI) |
  |---|---|---|---|---|
  | BTC | 5,178 | 966 | +4.8¢ | **−1.6¢ [−2.8, −0.2]** |
  | ETH | 3,515 | 850 | +5.2¢ | **−2.4¢ [−4.0, −1.0]** |
  | SOL | 2,243 | 733 | +4.8¢ | **−3.0¢ [−4.8, −1.2]** |
  | XRP | 1,039 | 577 | +4.2¢ | −1.6¢ [−3.5, +0.3] |
  | HYPE | 2,269 | 817 | +4.3¢ | **−2.0¢ [−3.7, −0.3]** |

  When the model disagrees with the price, **the price is usually right**. The model's apparent edge is mostly its
  own error.
- **Information beyond the price (stacking):** only HYPE has enough quote history for one fold. Its apparent gain
  over the mid (+0.146 log loss) is **very likely an artifact of illiquid quotes**: 23% of KXHYPE quotes have spreads
  ≥20¢ and only 2.4% of minute candles traded, so the mid is a poor probability. The tradable test (5.5) shows no
  edge.

### 5.5 Backtests (Tier Q; next-minute fills, official fees, size capped by volume; exploratory)
| Strategy | trades | event-hours | net P&L | profit factor | P&L per trade (95% CI) | predicted → realized edge |
|---|---|---|---|---|---|---|
| BTC raw model | 1,312 | 576 | **−$524.81** | 0.91 | −$0.40 [−1.39, +0.57] | +10.8¢ → −0.7¢ |
| ETH raw model | 744 | 387 | **−$898.32** | 0.66 | −$1.21 [−2.05, −0.33] | +12.0¢ → −3.3¢ |
| SOL raw model | 166 | 135 | +$6.36 | 1.02 | +$0.04 [−1.28, +1.47] | +13.2¢ → −1.6¢ |
| XRP raw model | 66 | 63 | **−$120.50** | 0.22 | −$1.83 [−2.77, −0.88] | +11.0¢ → −8.5¢ |
| HYPE raw model | 156 | 124 | **−$194.92** | 0.41 | −$1.25 [−2.17, −0.21] | +11.4¢ → −5.7¢ |
| HYPE stacked | 7 | 6 | +$16.51 | 6.71 | +$2.36 [−0.61, +4.98] | — |
| HYPE stacked + event selector | 5 | 4 | +$18.75 | 29.8 | +$3.75 [+0.40, +6.28] | — |
| BTC, ETH, SOL, XRP stacked variants | 0 | — | — | — | — | not enough quote days for a fold |

- **Combined raw-model result: −$1,732 over 2,444 trades.**
- The two positive HYPE stacked results rest on **4–6 event-hours**. One event is 64–71% of their P&L, against a
  frozen 5% limit. **They are noise-level and not evidence of anything.**
- **Hansen SPA** across all 15 variants: p = 0.295. No variant beats doing nothing after accounting for
  multiple testing.
- **Cross-strike arbitrage:** 0 violations below $1 at decision time on any asset.

### 5.6 Correlated positions (P6) and execution realism (Tier D)
- **Correlation:** 15-minute index returns are highly correlated (15 non-overlapping 14-day windows). BTC–ETH ρ ≈
  0.88; BTC/ETH/SOL/XRP pairs 0.79–0.88; HYPE pairs about 0.58.
- **Joint risk:** with one at-the-money YES contract per asset in the same hour, CVaR95 is **$2.50 jointly vs $1.66
  if independent (×1.51)**. Per-asset caps understate joint risk, so the portfolio CVaR cap must stay in force.
- **Execution:** 161 comparable paper fills show no significant difference between actual and Tier Q assumed fill
  prices (CI [−0.9¢, +0.3¢]), and the 5-minute markout is not significantly negative. The sample is too small
  (B8 = INSUFFICIENT-DATA).
- **Macro:** BTC volatility around FOMC releases is 8.1× control weeks (95% CI 4.9–13.6), from 5 events only.

### 5.7 Strategy ranking (frozen criteria)
All 15 strategy variants (5 assets × raw / stacked / stacked + selector): official verdict **INSUFFICIENT-DATA**.
B1 fails everywhere (Tier Q out-of-sample days = 0 by design; Tier Q is exploratory).

The *indicative* column applies the same thresholds with only B1 lifted. It is descriptive only and does not
change any verdict.

| Rank | Strategy | trades | net P&L | P&L/trade 95% lo | indicative criteria FAILED on current evidence |
|---|---|---|---|---|---|
| 1 | HYPE stacked + event selector | 5 | +$18.75 | +$0.40 | B7 (and its largest single event is 71% of P&L, against the 5% limit; B9 is not evaluated) |
| 2 | HYPE stacked | 7 | +$16.51 | −$0.61 | B5, B6, B7 |
| 3 | SOL raw model | 166 | +$6.36 | −$1.28 | B4, B5, B7 |
| 4 | BTC raw model | 1,312 | −$524.81 | −$1.39 | B4, B5, B7 |
| 5 | ETH raw model | 744 | −$898.32 | −$2.05 | B4, B5, B7 |
| 6 | HYPE raw model | 156 | −$194.92 | −$2.17 | B4, B5, B6, B7 |
| 7 | XRP raw model | 66 | −$120.50 | −$2.77 | B4, B5, B7 |
| 8–15 | BTC / ETH / SOL / XRP stacked (± selector) | 0 | — | — | B7; no trades (no fold possible) |

All official verdicts are **INSUFFICIENT-DATA**. Ranking order: criteria passed, then the lower 95% bound of P&L per
trade, then net P&L. Ranking among unvalidated strategies is descriptive. **No strategy qualifies for promotion.** All stay
experimental (shadow / paper only).

## 6. Verdicts, limitations and recommendation

### 6.1 Verdict
- **Implementation:** Stage 2 deliverables complete. Backfill, data-quality gate, volatility, calibration,
  market-relative tests, backtests, SPA, cross-asset risk, execution realism, registry and report are all working
  and tested.
- **Statistical evidence of profitable trading: NONE.**
  - **No validated strategies:** 0 of 15 meet the frozen criteria. All are INSUFFICIENT-DATA, mostly because quote
    history is too short.
  - **Evidence against the model edge:** the evidence that does exist (winner's curse on 4 of 5 assets, raw-model
    backtests −$1,732, SPA p = 0.295) points *against* a tradable edge from the current model.
- The frozen acceptance thresholds were not changed.

### 6.2 Limitations
1. **Quote history is the binding constraint.**
   - Kalshi's historical candles start at the 2026-09-22 cutoff, which leaves 20–29 days before the 30-day lockbox.
   - One 14/3/7 exploratory fold needs ≥24 days, so stacked strategies traded only on HYPE.
   - B1 (90 out-of-sample days) can't be met from history at all; it needs forward collection.
2. **The lockbox was not evaluated.** That is deliberate: it is reserved for frozen candidates, and there are none.
3. **HYPE settlement source before about 2026-06-11.**
   - Kalshi's HYPE expiration values match our recomputed CF settlement 0% of the time in April–May and 100% from
     mid-June onward (mean deviation 4 bp).
   - Early HYPE outcome modelling therefore carries a small basis error. Tier Q (Oct–Nov) is unaffected.
4. **Illiquid quotes (HYPE and SOL ranges):**
   - wide spreads and missing bids make mid-based statistics (market calibration, stacking gains) unreliable;
   - only executable-price tests are trustworthy.
5. **Criteria the pipeline never evaluates:**
   - B2-traded (traded-subset log-loss CI) is never computed;
   - B9 has no frozen portfolio-CVaR threshold.
   - Both will stay INSUFFICIENT-DATA until you approve a definition. I did not invent one.
6. **Small samples:** Tier D has 161 comparable fills and FOMC has 5 events.
7. **Fill realism:** backtests use top-of-book 1-minute candles. Displayed size is unknown, and multi-leg fills
   aren't guaranteed.
8. **Bias rule:** the frozen ±10% volatility-bias rule is strict. 139 of 140 forecaster–asset combinations fail it in at least one
   regime, even when they beat the baseline on QLIKE.

### 6.3 Recommendations (for your decision; none have been implemented)
1. **Do not promote any strategy and do not enable real-money trading.** Keep every strategy in shadow / paper mode.
2. **Keep the live terminal collecting quotes in reduced mode.**
   - Forward data is the only way to reach B1. At the current pace, about 90 more days gives one
     criteria-eligible test window.
   - Re-run `scripts/research_stage2.py` monthly. The pipeline is ready.
3. **Retire or rework the raw-model selection rule.** "Buy where the model exceeds the ask" is adverse-selected on
   every asset. Any future model edge must be measured *net of the market price* (stacking), not against the model's
   own probability.
4. **Pre-register (before looking) the favourite–longshot hypothesis.** "Sell overpriced longshots / buy
   favourites at executable prices after fees" should be tested as a new strategy family. It is *only a hypothesis*;
   this run measured it at mid prices.
5. **Decide the two undefined criteria:** a B2-traded computation and a portfolio-CVaR cap for B9. Freeze them as
   a new criteria version *before* the next run.
6. **Restrict HYPE outcome research to ≥2026-06-11**, or source the earlier reference index.
7. **Keep the cross-asset CVaR cap.** Joint same-hour risk is 1.5× the independent estimate.

### 6.4 Constraints confirmed at completion
- **Storage:** archive 0.96 GB of the 6 GB budget; 26 GB free (floor 15 GB); collection REDUCED (level 1). Research
  data 127 MB.
- **Trading:** `live_trading_enabled = false`; the REST client is read-only (non-GET requests are refused in code).
  All trading is paper; experimental strategies are shadow-only.
- **Other systems:** the dashboard (:3100) and paper trading are running. No other project was touched.
- **Stage 3 has not been started.** It requires your explicit approval.
