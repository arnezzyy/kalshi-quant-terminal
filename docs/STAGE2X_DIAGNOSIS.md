# Stage 2 extension — X0: why the Stage 2 strategies failed

Source: `scripts/research_ext.py diag` → `data/parquet/research/reports/stage2x_diag_20261125_1745.json`.

**Data role:** DEVELOPMENT ONLY. These are the pre-lockbox Tier Q panels (2026-09-22 → 10-24, 20–29 days per
asset).
- The script asserts that no lockbox row is read.
- This data was already used in Stage 2, so **everything below is descriptive and hypothesis-generating. Nothing
  here is evidence of profitability.**

CIs are 95%, with bootstrap resampling clustered by event-hour. Edges are ¢ per contract, at the executable ask,
after the taker fee.

## Headline
1. **The market already contains the model's information on BTC and ETH.**
   - On fresh (quote ≤60 s old) liquid quotes, the model's log loss is no better than the mid: BTC −0.04
     [−0.25, +0.13], ETH −0.07 [−0.36, +0.20] (×10⁻²).
   - The slope β of the outcome residual (y − mid) on the disagreement (p − mid) is 0.08 [−0.09, 0.26] for BTC
     and 0.13 [−0.08, 0.34] for ETH. **The model should get ~0 weight against the price.**
2. **On SOL, XRP and HYPE the model keeps a little information, but less than the raw rule assumed.**

   | Asset | β on fresh liquid quotes |
   |---|---|
   | SOL | 0.23 [−0.03, 0.49] |
   | XRP | **0.53 [0.29, 0.78]** |
   | HYPE | **0.48 [0.23, 0.72]** |

   The raw Stage 2 rule acts as if β = 1, so it overstates every edge by a factor of 2 to 10 or more.
3. **Winner's curse.** The Stage 2 rule (p − ask − fee ≥ 2¢) picks 5–9% of rows. On them it predicts +4.2 to
   +5.2¢ and realizes −1.6 to −3.0¢. The model is also more mis-calibrated on the selected rows (ECE 0.064–0.078)
   than on all rows (0.006–0.014).
4. **The loss is concentrated where the market is most informed or least executable.**
   - **5 minutes before close:** −2.8¢ (BTC) to −7.0¢ (HYPE), significant on every asset. The 60-second
     settlement average is mostly determined by then, and the market prices live spot more precisely than a
     minute-bar model.
   - **Spreads ≥4¢:** −2.5 to −8.2¢. Wide or stale books cause adverse selection.
   - **1¢ spreads:** about 0 or positive (XRP +2.8 [+1.2, +4.4]; HYPE +2.9 [−0.6, +6.6]).
5. **Favourite–longshot bias at executable prices** (model-free, two-sided quotes with spread ≤2¢, both sides,
   pooled):

   | Ask bucket | Net edge (¢) |
   |---|---|
   | 0.03–0.07 | −2.1 [−2.5, −1.7] |
   | 0.07–0.15 | −3.0 [−3.8, −2.3] |
   | 0.15–0.30 | −3.1 [−4.2, −2.0] |
   | 0.30–0.50 | −2.6 [−3.9, −1.2] |
   | 0.50–0.70 | −2.4 [−3.8, −1.1] |
   | 0.70–0.85 | −0.5 [−1.6, +0.7] |
   | 0.85–0.93 | +0.3 [−0.6, +1.2] |
   | 0.93–0.97 | +0.5 [−0.2, +1.1] |
   | 0.97–1.00 | 0.0 [−0.3, +0.3] |

   - **Buying anything below 70¢ at the ask loses significantly. Buying favourites at the ask is only
     break-even.**
   - The bias explains a large share of the raw model's losses: 76% of its selections (10,769 of 14,244) were priced below 70¢.
   - It does **not** offer a taker edge on the favourite side. A *maker* version (resting bids on the favourite
     side) cannot be simulated reliably from 1-minute top-of-book candles.

## Cause attribution
| Cause | Verdict | Key evidence |
|---|---|---|
| Overestimated volatility | **No** | Bias ratio = realized/forecast; under-forecast in mid regimes (Stage 2 P3). |
| Probability calibration | Minor | ECE 0.006–0.014 on all rows. Slope > 1 on the development window, against 0.91–0.94 over the full 126-day P4 panel, so calibration drifts between periods. |
| Favourite–longshot bias | **Major contributor** | Most raw buys were in the <70¢ buckets that lose model-free. |
| Poor trade selection | **Primary** | The β=1 assumption; a 2¢ haircut against model–market disagreement with SD 2.8–20¢; selection on disagreement. |
| Liquidity / execution | **Major contributor** | Spread ≥4¢ → −2.5 to −8.2¢; placeholder quotes in one-sided books are not executable. |
| Short-horizon efficiency | **Major contributor** | 5-minute decisions are the worst bucket on every asset. |
| Correlated contracts | Variance, not mean | Several strikes per event-hour; ρ 0.79–0.88 across assets. |
| Historical data limits | Validation limit | 20–29 development days; quotes up to 300 s stale (the 90th percentile is 60–240 s). |
| **Implementation issue found** | Diagnostics only | The quote-staleness tolerance (300 s) let the model look better than the mid in log loss (e.g. ETH +1.54 on all rows against −0.07 on fresh). Backtests were not affected because they fill at the next minute's quote. Future research uses ≤60 s. |

## Consequences for the frozen hypotheses (X2), before anything is frozen
- **H1 (favourite–longshot), reframed:**
  - As a *taker* strategy it shows no edge in development data (favourites at the ask ≈ 0), so it is demoted.
  - It becomes (a) a **gate rule**: never buy below 0.70 without stronger evidence, and (b) a forward-only,
    shadow *maker* hypothesis using our own order-book archive.
- **H2 (market-relative shrinkage):** the strongest candidate.
  - Restricted to SOL, XRP and HYPE, fresh quotes, spread ≤2¢, τ ≥ 15 minutes.
  - Weight = the lower β bound, fitted on development data only.
  - BTC and ETH get weight 0, which means NO TRADE.
- **H3 (volatility recalibration):** kept only as an input to H2. Development calibration drift argues against
  fine-tuning σ.
- **H4 (macro events) and H5 (order-book imbalance):** forward-only, unchanged.
- **Gate additions** (section 4 of the plan):
  - quote age ≤ 60 s;
  - spread ≤ 2–3¢ for taker entries;
  - no entries at τ = 5 minutes;
  - no taker entries below 0.70 unless a confirmed hypothesis covers them.

These are proposals. The exact frozen specs are written in X2 and need your approval before the lockbox opens.
