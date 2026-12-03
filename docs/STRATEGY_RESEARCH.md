# Strategy research notes (Stage 1)

**Model version: A-1.1** (2026-11-23). **Objective:** find statistically defensible mispricings *after* execution costs and model uncertainty, not to
predict direction. **No strategy is validated.** Every `StrategyOutput` carries `validated=False` until Stage 2
walk-forward evaluation.

## Contract facts (verified 2026-11-22 from live `rules_primary`)
- Hourly series:
  - BTC: KXBTCD (above/below), KXBTC (range)
  - ETH: KXETHD, KXETH
  - SOL: KXSOLD, KXSOLE
  - XRP: KXXRPD, KXXRP
  - HYPE: KXHYPED, KXHYPE
- Settlement: YES if the **simple average of the 60 seconds of the CF Benchmarks RTI before the close** meets
  the strike condition. Indices: BRTI, ETHUSD_RTI, SOLUSD_RTI, XRPUSD_RTI, HYPEUSD_RTI.
- **Exact window, verified 2026-11-23** against Kalshi's official expiration values for the 02:00 UTC settlement,
  using official CF history: the average of the 60 **whole-second** RTI values at close−60 s, …, close−1 s.
  The close tick is **excluded**.
  - BTC: 60795.4683 vs official 60795.47
  - ETH: 1708.8613 vs 1708.86
  - XRP: 0.918223 vs 0.9182
  - HYPE: 62.050973 vs 62.0510
  - The (close−60 s, close] convention gives 60795.0037 for BTC, which is wrong.
  - Live `cfbenchmarks_value` ticks arrive at exactly 1 Hz on whole seconds (median latency 30 ms), so the live
    feed carries exactly the settlement inputs.
- Each market's rule is parsed individually (`parse_settlement_rule`). A market whose text doesn't reference the
  expected CF index or the 60 s averaging clause is tracked but can never be traded.

## A — digital pricing of the settlement average
The index is modelled as a driftless martingale with per-second volatility σ (lognormal ticks).

- **LN-MM** (closed form). The remaining sum of window ticks S has exact moments:
  - E[S] = n·S0
  - E[S²] = S0² Σᵢⱼ exp(σ² min(tᵢ,tⱼ))

  These are matched to a lognormal. Inside the window, already-observed ticks are fixed and only the remaining
  seconds are random. The model is evaluated with EWMA, GARCH(1,1)-t and realized σ.
- **T-MC.** Student-t shocks (ν from the GARCH fit, default 4), unit-variance scaled. The pre-window horizon
  shock is the variance-normalised sum of per-minute t draws (A-1.1; A-1.0 used one 1-minute-shaped draw for the
  whole horizon), followed by one-second steps through the window. 20k paths per (asset, expiry), reused for
  every strike.
- **GARCH member (A-1.1):** uses the average of the multi-step variance forecast up to the close. A-1.0 applied the
  1-minute-ahead variance flat over the horizon, which overstated vol after spikes.
- **σ inputs:**
  - 1-minute log returns of the official index.
  - Warm start: 6 h of official CF history (passthrough, whole-second ticks) plus older Coinbase 1m candles
    labelled `reference`, used for volatility only.
  - An hour-of-day factor, shrunk toward 1.
- **Ensemble:** equal-weight mean. Stage 2 calibrates the weights. Uncertainty combines:
  - model dispersion
  - |dP/dσ| × σ standard error (≈1/√(2n))
  - Monte Carlo error
  - a 0.5 pp floor
- **Tests:** ATM ≈ 0.5, monotone in strike, complement and bracket additivity, τ→0 indicator,
  closed form vs Gaussian MC, averaging reducing dispersion vs a spot digital.

## B — market mispricing
Fair value (A) is compared with **executable** asks, never mids. Deribit DVOL (BTC/ETH 30-day implied) is
recorded as a feature only. Blending implied vol into fair value needs Stage 2 evidence, because a 30-day
implied vol is not an hourly vol.

## C — cross-strike / relative value
- **Vertical:** YES(K1) + NO(K2) with K1 < K2 pays at least $1 in every state. An all-in cost below $1 is a locked
  edge.
- **Range basket:** checked only after verifying the brackets are contiguous with exactly one tail on each side.
  Buying every bracket pays exactly $1.
- Mid-price monotonicity violations are flagged. All C outputs are observation-only: multi-leg legging risk is
  never auto-traded.

## D — microstructure
Spread, top depth, depth-walk slippage, top-3 imbalance, quote revisions per minute, 5-minute trade
count/volume, and taker-flow imbalance (adverse-selection warning). D is an executability **constraint**, not a
probability.

## E — momentum / mean reversion
1/3/5/15/30-minute returns, vol-normalised z-returns, MA slopes, a 1m-vs-5m reversal feature, and a
reference-VWAP deviation. These are archived only and have **no influence** on decisions until shown to add
out-of-sample value.

## F — news & regime (risk filter only)
- **Elevated:** a verified item with significance ≥ 0.5 in the last 30 min. Multiplies uncertainty by 1.5.
- **Block:** an item with significance ≥ 0.8 within 10 min, or a scheduled release (from
  `config/macro_calendar.json`) between −5 and +10 min.
- No directional use. The LLM extraction hook is off by default.

## Unified decision engine
For each side:
1. Conservative probability p_c = p − k·σ (k = 1).
2. Walk the executable asks level by level while the marginal p_c − price − fee ≥ `min_net_edge` (default 2¢).
3. Cap size by min(per-position, event, correlated and daily-loss room). Each cap is the smaller of its
   percentage and dollar limit.
4. Apply cent-rounded fees to the final size and recheck. The spread is not deducted separately, because the
   ask already includes it.

Gates: benchmark freshness (≤5 s), rule verified, book synced, spread ≤ 10¢, depth ≥ 5, no new entries within
90 s of settlement, news block, emergency stop.

Rank = conservative total EV ÷ (1 + 10·spread). `NO_TRADE` is returned explicitly with reasons.

## Planned Stage 2 work (not started; needs your approval)
- Chronological walk-forward on archived books and benchmark data.
- Brier score, log loss and reliability curves per model, asset and regime.
- Net P&L using archived depth, with fill-rate analysis.
- Multiple-testing control.
- Correlation-aware evaluation: strikes within one hour are highly dependent outcomes.
- Acceptance criteria you set.

## Known calibration issues carried into Stage 2 (deliberately not tuned in Stage 1)
- 1-minute returns overstate ~1 h volatility: 15-minute variance ratios on the official indices were 0.71–0.87.
- EWMA λ = 0.97 on 1-minute data is a ~23-minute half-life and reacts strongly to bursts.
- Equal ensemble weights; uncertainty multiplier k = 1; time-of-day factor estimated from a short history.
- On 2026-11-23 03:30 UTC the model's EWMA/GARCH vol (81–111%) was far above market-implied vol (52–61%) and the
  official 15-minute realized vol (≈50–56%). That gap produced long-wing trades.
