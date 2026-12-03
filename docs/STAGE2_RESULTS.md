<!-- generated from stage2_20261124_2055.json -->
## Research results (auto-generated)

### Data quality gate (A1): recomputed settlement vs Kalshi expiration value

| Asset | settled hours | complete CF windows | coverage | matched | match rate |
|---|---|---|---|---|---|
| BTC | 5621 | 5613 | 0.999 | 5613 | 1.0000 |
| ETH | 5621 | 5611 | 0.998 | 5611 | 1.0000 |
| HYPE | 5624 | 5057 | 0.899 | 3858 | 0.7629 |
| SOL | 5628 | 5615 | 0.998 | 5615 | 1.0000 |
| XRP | 5624 | 5593 | 0.995 | 5593 | 1.0000 |

### BTC

**Volatility (P3)** — 9 walk-forward folds; chosen on validation: `{'rv1s_60m+season': 4, 'rv1s_60m': 1, 'har_1h_6h_24h+season': 3, 'ewma1m_0.99+season': 1}`

| Forecaster | test QLIKE | DM vs realized-60m (stat, p) | bias low/mid/high | accepted |
|---|---|---|---|---|
| har_1h_6h_24h+season | -14.726 | -4.22, 0.000 | 1.00/1.16/0.98 | no |
| rv1s_60m+season | -14.717 | -3.08, 0.002 | 1.17/1.30/0.93 | no |
| har_1h_6h_24h | -14.715 | -3.11, 0.002 | 0.97/1.14/0.99 | no |
| rv1s_60m | -14.710 | -2.55, 0.011 | 1.16/1.30/0.94 | no |
| ewma1m_0.97+season | -14.696 | -2.90, 0.004 | 1.20/1.29/0.86 | no |
| ewma1m_0.99+season | -14.694 | -1.20, 0.229 | 0.89/1.06/0.92 | no |
| ewma1m_0.97 | -14.692 | -2.37, 0.018 | 1.17/1.27/0.86 | no |
| ewma1m_0.99 | -14.673 | -0.16, 0.873 | 0.86/1.04/0.92 | no |

**Probability calibration vs official outcomes (P4, out-of-sample)**

| Model | rows | event-hours | OOS days | log loss | Brier | ECE | slope ± se |
|---|---|---|---|---|---|---|---|
| validated-vol model | 1069367 | 5902 | 126.0 | 0.0564 | 0.0157 | 0.0020 | 0.936 ± 0.004 |
| A-1.1-style vol | 1069367 | 5902 | 126.0 | 0.0565 | 0.0157 | 0.0019 | 0.930 ± 0.004 |
- Log-loss improvement of validated vol over A-1.1 (95% CI, event-hour clustered): 0.00014 [-0.00007, 0.00034]
- Momentum/mean-reversion features over the model (Δ log loss, 95% CI): -0.00002 [-0.00005, 0.00001]

**Tier Q — EXPLORATORY — not eligible for validation (quote history shorter than frozen walk-forward)** — rows 55560, quote days 22.1, exploratory folds 0

Market calibration (freq YES − mid by price bucket): 0.00-0.03: -0.006 (n=24559), 0.03-0.07: -0.026 (n=7278), 0.07-0.15: -0.015 (n=3030), 0.15-0.30: -0.003 (n=2902), 0.30-0.50: 0.007 (n=1833), 0.50-0.70: 0.016 (n=1231), 0.70-0.85: 0.024 (n=968), 0.85-0.93: 0.008 (n=924), 0.93-0.97: 0.010 (n=1047), 0.97-1.00: 0.003 (n=11788)
- selection_raw_model: 5178 buys over 966 event-hours; predicted edge 0.0478, realized -0.0156 [-0.0282, -0.0019], realized/predicted -0.33

| Backtest (Tier Q, exploratory) | trades | event-hours | net P&L | P&L/trade (95% CI) | profit factor | pred. edge | realized edge |
|---|---|---|---|---|---|---|---|
| S_raw_model | 1312 | 576 | -524.81 | -0.400 [-1.395, 0.570] | 0.91 | 0.1085 | -0.0073 |
| S_stacked | 0 | — | — | — | — | — | — |
| S_stacked_event_selector | 0 | — | — | — | — | — | — |
- Cross-strike verticals: 0 below $1 at decision; 0 still executable next minute (mean locked edge —).

### ETH

**Volatility (P3)** — 9 walk-forward folds; chosen on validation: `{'ewma1m_0.99+season': 1, 'rv1s_60m': 2, 'realized_60m': 1, 'har_1h_6h_24h+season': 4, 'rv1s_60m+season': 1}`

| Forecaster | test QLIKE | DM vs realized-60m (stat, p) | bias low/mid/high | accepted |
|---|---|---|---|---|
| har_1h_6h_24h+season | -14.161 | -2.04, 0.041 | 0.97/1.01/1.05 | yes |
| rv1s_60m+season | -14.159 | -1.54, 0.125 | 1.10/1.20/1.11 | no |
| rv1s_60m | -14.156 | -1.31, 0.190 | 1.11/1.21/1.13 | no |
| har_1h_6h_24h | -14.155 | -1.59, 0.113 | 0.95/0.99/1.05 | no |
| ewma1m_0.97 | -14.147 | -1.51, 0.132 | 1.28/1.19/0.89 | no |
| ewma1m_0.97+season | -14.146 | -1.56, 0.119 | 1.29/1.21/0.90 | no |
| realized_60m | -14.132 | 0.00, 1.000 | 1.36/1.22/0.85 | no |
| realized_60m+season | -14.128 | 0.74, 0.459 | 1.37/1.24/0.86 | no |

**Probability calibration vs official outcomes (P4, out-of-sample)**

| Model | rows | event-hours | OOS days | log loss | Brier | ECE | slope ± se |
|---|---|---|---|---|---|---|---|
| validated-vol model | 549026 | 5898 | 126.0 | 0.0732 | 0.0202 | 0.0032 | 0.928 ± 0.005 |
| A-1.1-style vol | 549026 | 5898 | 126.0 | 0.0732 | 0.0202 | 0.0031 | 0.915 ± 0.005 |
- Log-loss improvement of validated vol over A-1.1 (95% CI, event-hour clustered): 0.00007 [-0.00042, 0.00050]
- Momentum/mean-reversion features over the model (Δ log loss, 95% CI): 0.00001 [-0.00004, 0.00006]

**Tier Q — EXPLORATORY — not eligible for validation (quote history shorter than frozen walk-forward)** — rows 40396, quote days 22.1, exploratory folds 0

Market calibration (freq YES − mid by price bucket): 0.00-0.03: -0.009 (n=13702), 0.03-0.07: -0.034 (n=5762), 0.07-0.15: -0.048 (n=3700), 0.15-0.30: -0.053 (n=2842), 0.30-0.50: -0.066 (n=1874), 0.50-0.70: 0.048 (n=1050), 0.70-0.85: 0.053 (n=890), 0.85-0.93: 0.033 (n=808), 0.93-0.97: 0.015 (n=997), 0.97-1.00: 0.006 (n=8771)
- selection_raw_model: 3515 buys over 850 event-hours; predicted edge 0.0516, realized -0.0240 [-0.0396, -0.0101], realized/predicted -0.47

| Backtest (Tier Q, exploratory) | trades | event-hours | net P&L | P&L/trade (95% CI) | profit factor | pred. edge | realized edge |
|---|---|---|---|---|---|---|---|
| S_raw_model | 744 | 387 | -898.32 | -1.207 [-2.052, -0.331] | 0.66 | 0.1203 | -0.0332 |
| S_stacked | 0 | — | — | — | — | — | — |
| S_stacked_event_selector | 0 | — | — | — | — | — | — |
- Cross-strike verticals: 0 below $1 at decision; 0 still executable next minute (mean locked edge —).

### SOL

**Volatility (P3)** — 9 walk-forward folds; chosen on validation: `{'har_1h_6h_24h+season': 3, 'rv1s_60m+season': 3, 'realized_60m+season': 1, 'rv15m_24h+season': 1, 'rv1s_60m': 1}`

| Forecaster | test QLIKE | DM vs realized-60m (stat, p) | bias low/mid/high | accepted |
|---|---|---|---|---|
| rv1s_60m+season | -13.768 | -1.70, 0.089 | 0.82/1.06/0.98 | no |
| rv1s_60m | -13.763 | -1.37, 0.171 | 0.81/1.05/0.98 | no |
| har_1h_6h_24h+season | -13.763 | -2.59, 0.010 | 1.14/1.06/0.90 | no |
| ewma1m_0.97+season | -13.759 | -3.52, 0.000 | 1.29/1.15/0.78 | no |
| har_1h_6h_24h | -13.758 | -2.14, 0.032 | 1.11/1.04/0.89 | no |
| ewma1m_0.97 | -13.757 | -2.90, 0.004 | 1.27/1.13/0.76 | no |
| ewma1m_0.99+season | -13.741 | -0.38, 0.707 | 1.02/0.97/0.81 | no |
| realized_60m+season | -13.737 | -0.27, 0.789 | 1.33/1.16/0.74 | no |

**Probability calibration vs official outcomes (P4, out-of-sample)**

| Model | rows | event-hours | OOS days | log loss | Brier | ECE | slope ± se |
|---|---|---|---|---|---|---|---|
| validated-vol model | 435262 | 5779 | 126.0 | 0.0935 | 0.0266 | 0.0029 | 0.940 ± 0.005 |
| A-1.1-style vol | 435262 | 5779 | 126.0 | 0.0928 | 0.0265 | 0.0030 | 0.939 ± 0.005 |
- Log-loss improvement of validated vol over A-1.1 (95% CI, event-hour clustered): -0.00071 [-0.00152, 0.00013]
- Momentum/mean-reversion features over the model (Δ log loss, 95% CI): 0.00002 [-0.00005, 0.00009]

**Tier Q — EXPLORATORY — not eligible for validation (quote history shorter than frozen walk-forward)** — rows 32766, quote days 20.1, exploratory folds 0

Market calibration (freq YES − mid by price bucket): 0.00-0.03: -0.013 (n=6662), 0.03-0.07: -0.026 (n=4534), 0.07-0.15: -0.018 (n=2016), 0.15-0.30: -0.042 (n=2526), 0.30-0.50: -0.308 (n=4793), 0.50-0.70: -0.012 (n=2488), 0.70-0.85: 0.118 (n=1835), 0.85-0.93: 0.038 (n=1084), 0.93-0.97: 0.024 (n=1015), 0.97-1.00: 0.010 (n=5813)
- selection_raw_model: 2243 buys over 733 event-hours; predicted edge 0.0480, realized -0.0304 [-0.0482, -0.0120], realized/predicted -0.63

| Backtest (Tier Q, exploratory) | trades | event-hours | net P&L | P&L/trade (95% CI) | profit factor | pred. edge | realized edge |
|---|---|---|---|---|---|---|---|
| S_raw_model | 166 | 135 | 6.36 | 0.038 [-1.278, 1.468] | 1.02 | 0.1322 | -0.0159 |
| S_stacked | 0 | — | — | — | — | — | — |
| S_stacked_event_selector | 0 | — | — | — | — | — | — |
- Cross-strike verticals: 0 below $1 at decision; 0 still executable next minute (mean locked edge —).

### XRP

**Volatility (P3)** — 9 walk-forward folds; chosen on validation: `{'har_1h_6h_24h+season': 4, 'rv1s_60m+season': 1, 'realized_60m': 1, 'ewma1m_0.97': 2, 'ewma1m_0.97+season': 1}`

| Forecaster | test QLIKE | DM vs realized-60m (stat, p) | bias low/mid/high | accepted |
|---|---|---|---|---|
| har_1h_6h_24h+season | -13.862 | -1.48, 0.138 | 1.08/0.98/1.13 | no |
| ewma1m_0.97+season | -13.856 | -1.22, 0.224 | 1.25/1.02/0.82 | no |
| ewma1m_0.97 | -13.854 | -0.87, 0.383 | 1.23/1.00/0.80 | no |
| har_1h_6h_24h | -13.851 | -0.35, 0.726 | 1.06/0.96/1.14 | no |
| realized_60m+season | -13.847 | -0.43, 0.665 | 1.30/1.03/0.78 | no |
| realized_60m | -13.846 | 0.00, 1.000 | 1.27/1.01/0.76 | no |
| ewma1m_0.99+season | -13.832 | 1.02, 0.306 | 0.98/0.87/0.83 | no |
| ewma1m_0.99 | -13.819 | 1.80, 0.072 | 0.96/0.85/0.81 | no |

**Probability calibration vs official outcomes (P4, out-of-sample)**

| Model | rows | event-hours | OOS days | log loss | Brier | ECE | slope ± se |
|---|---|---|---|---|---|---|---|
| validated-vol model | 124101 | 5898 | 126.0 | 0.1069 | 0.0307 | 0.0070 | 0.914 ± 0.009 |
| A-1.1-style vol | 124101 | 5898 | 126.0 | 0.1066 | 0.0307 | 0.0075 | 0.934 ± 0.010 |
- Log-loss improvement of validated vol over A-1.1 (95% CI, event-hour clustered): -0.00035 [-0.00086, 0.00010]
- Momentum/mean-reversion features over the model (Δ log loss, 95% CI): -0.00026 [-0.00041, -0.00014]

**Tier Q — EXPLORATORY — not eligible for validation (quote history shorter than frozen walk-forward)** — rows 13187, quote days 20.1, exploratory folds 0

Market calibration (freq YES − mid by price bucket): 0.00-0.03: -0.012 (n=6019), 0.03-0.07: -0.033 (n=928), 0.07-0.15: -0.042 (n=422), 0.15-0.30: -0.068 (n=387), 0.30-0.50: -0.158 (n=672), 0.50-0.70: 0.073 (n=385), 0.70-0.85: 0.061 (n=403), 0.85-0.93: 0.048 (n=490), 0.93-0.97: 0.031 (n=495), 0.97-1.00: 0.011 (n=2986)
- selection_raw_model: 1039 buys over 577 event-hours; predicted edge 0.0416, realized -0.0159 [-0.0349, 0.0032], realized/predicted -0.38

| Backtest (Tier Q, exploratory) | trades | event-hours | net P&L | P&L/trade (95% CI) | profit factor | pred. edge | realized edge |
|---|---|---|---|---|---|---|---|
| S_raw_model | 66 | 63 | -120.50 | -1.826 [-2.768, -0.877] | 0.22 | 0.1100 | -0.0850 |
| S_stacked | 0 | — | — | — | — | — | — |
| S_stacked_event_selector | 0 | — | — | — | — | — | — |
- Cross-strike verticals: 0 below $1 at decision; 0 still executable next minute (mean locked edge —).

### HYPE

**Volatility (P3)** — 8 walk-forward folds; chosen on validation: `{'ewma1m_0.99+season': 2, 'har_1h_6h_24h+season': 5, 'har_1h_6h_24h': 1}`

| Forecaster | test QLIKE | DM vs realized-60m (stat, p) | bias low/mid/high | accepted |
|---|---|---|---|---|
| har_1h_6h_24h+season | -13.305 | -4.04, 0.000 | 0.99/1.05/0.87 | no |
| har_1h_6h_24h | -13.297 | -4.06, 0.000 | 0.97/1.04/0.87 | no |
| ewma1m_0.99+season | -13.292 | -2.10, 0.036 | 1.11/1.12/0.82 | no |
| ewma1m_0.99 | -13.286 | -1.93, 0.053 | 1.10/1.12/0.82 | no |
| ewma1m_0.995+season | -13.282 | -1.58, 0.113 | 0.93/1.03/0.88 | no |
| ewma5m_0.97+season | -13.276 | -1.42, 0.155 | 0.90/0.95/0.78 | no |
| rv1m_240m+season | -13.272 | -1.11, 0.266 | 1.02/1.06/0.85 | no |
| ewma1m_0.995 | -13.270 | -1.20, 0.232 | 0.91/1.02/0.88 | no |

**Probability calibration vs official outcomes (P4, out-of-sample)**

| Model | rows | event-hours | OOS days | log loss | Brier | ECE | slope ± se |
|---|---|---|---|---|---|---|---|
| validated-vol model | 210458 | 5202 | 112.0 | 0.1211 | 0.0362 | 0.0037 | 0.990 ± 0.007 |
| A-1.1-style vol | 210458 | 5202 | 112.0 | 0.1221 | 0.0362 | 0.0034 | 0.915 ± 0.007 |
- Log-loss improvement of validated vol over A-1.1 (95% CI, event-hour clustered): 0.00098 [0.00040, 0.00160]
- Momentum/mean-reversion features over the model (Δ log loss, 95% CI): -0.00014 [-0.00031, 0.00003]

**Tier Q — EXPLORATORY — not eligible for validation (quote history shorter than frozen walk-forward)** — rows 41895, quote days 29.0, exploratory folds 1

Market calibration (freq YES − mid by price bucket): 0.00-0.03: -0.014 (n=9271), 0.03-0.07: -0.020 (n=4035), 0.07-0.15: -0.034 (n=2897), 0.15-0.30: -0.041 (n=3360), 0.30-0.50: -0.319 (n=8906), 0.50-0.70: 0.028 (n=3604), 0.70-0.85: 0.084 (n=1981), 0.85-0.93: 0.028 (n=1316), 0.93-0.97: 0.017 (n=1352), 0.97-1.00: 0.013 (n=5173)
- Stacking coefficient c (information beyond the price): 0.671 [0.590, 0.789]; OOS log-loss gain vs market: 0.14590 [0.13381, 0.15773]
- selection_raw_model: 2269 buys over 817 event-hours; predicted edge 0.0432, realized -0.0205 [-0.0370, -0.0027], realized/predicted -0.47
- selection_stacked: 129 buys over 87 event-hours; predicted edge 0.0365, realized 0.0157 [-0.0573, 0.0814], realized/predicted 0.43

| Backtest (Tier Q, exploratory) | trades | event-hours | net P&L | P&L/trade (95% CI) | profit factor | pred. edge | realized edge |
|---|---|---|---|---|---|---|---|
| S_raw_model | 156 | 124 | -194.92 | -1.249 [-2.169, -0.212] | 0.41 | 0.1138 | -0.0570 |
| S_stacked | 7 | 6 | 16.51 | 2.359 [-0.613, 4.983] | 6.71 | 0.1152 | 0.0208 |
| S_stacked_event_selector | 5 | 4 | 18.75 | 3.750 [0.400, 6.284] | 29.85 | 0.1198 | 0.1412 |
- Cross-strike verticals: 0 below $1 at decision; 0 still executable next minute (mean locked edge —).

### Execution realism (Tier D: own paper fills)
- Paper fills analysed: 342
- Markout 1 min: -0.0038 [-0.0102, 0.0021]; 5 min: 0.0042 [-0.0090, 0.0186]; settlement: -0.0408 [-0.0946, 0.0173]
- Actual fill − Tier Q assumed price: -0.0030 [-0.0094, 0.0035] → no significant difference

### Signals across assets
- FOMC event study (BTC): 5 events; vol ratio vs control weeks 8.14 [4.94, 13.58]
- Microstructure (own archive): {"n": 7237, "tickers": 288, "corr": 0.012304516796210583, "mean_imb_x_dmid_ci": {"point": 0.001023314382739261, "lo": -0.0007400897777579954, "hi": 0.0026389755938565486, "n_clusters": 257, "B": 2000}}
- Hansen SPA across 15 strategy variants: p = 0.295
- Total variants logged in the registry: 12

### Correlated positions (P6 cross-asset)
15 non-overlapping 14-day windows of 15-min official-index returns (point-in-time).

| Pair | mean ρ | min | max |
|---|---|---|---|
| BTC-ETH | 0.88 | 0.79 | 0.92 |
| BTC-SOL | 0.82 | 0.64 | 0.89 |
| BTC-XRP | 0.79 | 0.58 | 0.86 |
| BTC-HYPE | 0.58 | 0.43 | 0.71 |
| ETH-SOL | 0.85 | 0.72 | 0.90 |
| ETH-XRP | 0.80 | 0.61 | 0.85 |
| ETH-HYPE | 0.59 | 0.43 | 0.72 |
| SOL-XRP | 0.82 | 0.76 | 0.90 |
| SOL-HYPE | 0.61 | 0.44 | 0.76 |
| XRP-HYPE | 0.57 | 0.40 | 0.71 |

- Stress — same ATM YES contract on every asset in one hour: CVaR95 $2.50 jointly vs $1.66 if independent (×1.51). Per-asset caps understate joint risk.

### Acceptance (frozen criteria)

Ranking: verdict, then criteria passed, then lower 95% bound of P&L per trade, then net P&L. Rank among UNVALIDATED strategies is descriptive only — it is not evidence of profitability.

| # | Strategy | verdict | indicative* | trades | net P&L | P&L/trade 95% lo | B1 | B2 | B3 | B4 | B5 | B6 | B7 | B8 | B9 | indicative fails* |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | HYPE:S_stacked_event_selector | insufficient-data | insufficient-data | 5 | 18.75 | 0.400 | · | ·· | · | · | · | · | · | · | · | B7 |
| 2 | HYPE:S_stacked | insufficient-data | insufficient-data | 7 | 16.51 | -0.613 | · | ·· | · | · | · | · | · | · | · | B5, B6, B7 |
| 3 | SOL:S_raw_model | insufficient-data | insufficient-data | 166 | 6.36 | -1.278 | · | ·· | · | · | · | · | · | · | · | B4, B5, B7 |
| 4 | BTC:S_raw_model | insufficient-data | insufficient-data | 1312 | -524.81 | -1.395 | · | ·· | · | · | · | · | · | · | · | B4, B5, B7 |
| 5 | ETH:S_raw_model | insufficient-data | insufficient-data | 744 | -898.32 | -2.052 | · | ·· | · | · | · | · | · | · | · | B4, B5, B7 |
| 6 | HYPE:S_raw_model | insufficient-data | insufficient-data | 156 | -194.92 | -2.169 | · | ·· | · | · | · | · | · | · | · | B4, B5, B6, B7 |
| 7 | XRP:S_raw_model | insufficient-data | insufficient-data | 66 | -120.50 | -2.768 | · | ·· | · | · | · | · | · | · | · | B4, B5, B7 |
| 8 | BTC:S_stacked | insufficient-data | insufficient-data | 0 | — | — | · | ·· | · | · | · | · | · | · | · | B7 |
| 9 | BTC:S_stacked_event_selector | insufficient-data | insufficient-data | 0 | — | — | · | ·· | · | · | · | · | · | · | · | B7 |
| 10 | ETH:S_stacked | insufficient-data | insufficient-data | 0 | — | — | · | ·· | · | · | · | · | · | · | · | B7 |
| 11 | ETH:S_stacked_event_selector | insufficient-data | insufficient-data | 0 | — | — | · | ·· | · | · | · | · | · | · | · | B7 |
| 12 | SOL:S_stacked | insufficient-data | insufficient-data | 0 | — | — | · | ·· | · | · | · | · | · | · | · | B7 |
| 13 | SOL:S_stacked_event_selector | insufficient-data | insufficient-data | 0 | — | — | · | ·· | · | · | · | · | · | · | · | B7 |
| 14 | XRP:S_stacked | insufficient-data | insufficient-data | 0 | — | — | · | ·· | · | · | · | · | · | · | · | B7 |
| 15 | XRP:S_stacked_event_selector | insufficient-data | insufficient-data | 0 | — | — | · | ·· | · | · | · | · | · | · | · | B7 |

✅ PASS · ❌ FAIL · `·` INSUFFICIENT-DATA (B2 has two parts: all / traded).
\* *Indicative* = the same frozen thresholds applied with only the B1 sample-size gate lifted. DESCRIPTIVE ONLY: it shows where the available (too-short) evidence already points; it is not a verdict and changes no status.

Missing evidence per criterion (first strategy of each verdict):

- HYPE:S_stacked_event_selector: B1_sample_size=INSUFFICIENT-DATA; B2_beats_market_all=INSUFFICIENT-DATA; B2_beats_market_traded=INSUFFICIENT-DATA (missing lo); B3_incremental_information=INSUFFICIENT-DATA; B4_calibration_traded=INSUFFICIENT-DATA (missing slope_hi, slope_lo); B5_realized_edge=INSUFFICIENT-DATA; B6_net_economics=INSUFFICIENT-DATA; B7_multiple_testing=INSUFFICIENT-DATA; B8_execution_realism=INSUFFICIENT-DATA; B9_concentration=INSUFFICIENT-DATA (missing cvar_ok)
