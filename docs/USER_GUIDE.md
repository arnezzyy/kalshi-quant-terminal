# Kalshi Quant Terminal — user guide

A research and **paper-trading** workstation for Kalshi's hourly BTC / ETH / SOL / XRP / HYPE markets.
- **Market data:** real Kalshi.com production data and official CF Benchmarks settlement indices.
- **Execution:** simulated locally. **Real-money order placement is disabled in the backend.** The Kalshi REST client
  refuses every non-GET request in code.
- **Strategies:** none is statistically validated (Stage 2: 0 of 15). Every signal carries its validation label.

## 1. Start, stop and check

| What | Command |
|---|---|
| Backend status / start / stop / restart | `scripts/backend_ctl.sh status\|start\|stop\|restart` |
| Dashboard status / start / stop / restart | `scripts/frontend_ctl.sh status\|start\|stop\|restart` |
| Rebuild the dashboard after code changes | `scripts/frontend_ctl.sh rebuild` |
| Open the dashboard | http://localhost:3100 |
| Logs | `data/logs/backend.log`, `data/logs/frontend.log`, `data/logs/backfill_nightly.log` |
| Tests | `cd backend && .venv/bin/python -m pytest -q` |

**Process safety:**
- Both scripts refuse to start a second copy.
- Stops are graceful: the backend flushes its archive on SIGTERM.
- `frontend_ctl.sh` only touches the server listening on **:3100** whose working directory is this project. Other apps,
  such as the one on :3000, are never affected.

Neither process is managed by launchd, so after a reboot run `scripts/backend_ctl.sh start && scripts/frontend_ctl.sh start`.

## 2. Signal classes (read these first)

| Label | Meaning |
|---|---|
| **VALIDATED STRATEGY SIGNAL** | From a strategy that passed the frozen historical **and** forward criteria. **None exist today.** Only the research registry can grant it, and never automatically. |
| **EXPERIMENTAL PAPER-TRADE CANDIDATE** | The decision engine says TRADE: fresh official data, two-sided book, spread and depth limits, the fee + uncertainty margin and the risk limits all pass. The strategy is **not** validated, so this is paper only. |
| **RESEARCH WATCHLIST** | A model–market discrepancy of ≥ 5 points that does **not** clear the executable-EV and risk gates. The reason is always shown (e.g. "blocked by: daily loss limit"). It is not a trade. |
| **NO TRADE** | Everything else, with the engine's reasons. |

**Caution chips** carry Stage 2 / 2.5 lessons. They label signals but don't block them:
- *BTC/ETH: no extra info* (the model showed no information beyond the market price);
- *longshot <70¢* (taker buys below 70¢ lost 1–3¢/contract);
- *wide spread*, *≤10 min*, *stale book*;
- *related strikes* (same settlement price, so not independent bets).

## 3. Pages

- **Overview:** all five assets, with official CF RTI price, countdown to the next hourly close and a market-condition
  summary (calm, trending, volatile, volatility expanding or contracting, illiquid, event risk). The summary is
  *observations only*. Each asset also shows 15-minute vs long-run volatility, momentum in σ, nearest strike in σ to
  close, spreads and taker flow. Below that: the tiered opportunity and watchlist table, the paper account and exposure,
  connection and storage health, cross-asset correlation, news and recent notifications.
- **Charts:** pick an asset, hourly event and contract.
  - **Top panel:** official CF RTI (1 s line or 1 m candles) and CF 60 s average, Coinbase reference, SMA 5m, EMA 15m,
    VWAP (reference), strike lines, ±1σ/±2σ to close, and news, macro and settlement-window markers.
  - **Middle panel:** 5-minute move in σ units and top-of-book imbalance.
  - **Bottom panel:** YES bid/ask, model P(YES), model − market, signal markers and paper fills.
  - **Side panels:** signal class, model members, the event's probability ladder (market vs model) and conditions.
- **Scanner:** every live contract, refreshed every 2 s. For each contract it shows:
  - executable entry and liquidity at the ask;
  - model vs market probability for the side, uncertainty, fees and slippage;
  - conservative EV, return on capital at risk and time to close;
  - imbalance, news risk and existing exposure in the same event;
  - gate checks (x/10), cautions and the reason.

  Conservative EV is green **only** when executable now. Ranking order: class → conservative EV → |model − market|.
- **Strategy Inspector:** the full explanation for one contract:
  - the class label and all 10 decision-engine gates;
  - risk warnings;
  - historical reliability for that asset: Stage 2 predicted vs realized edge, backtest, model weight vs price, and this
    asset's paper record;
  - both sides' executable costs, the strategy outputs, the order book and the contract rules.

  **Paper-trade this decision** places a simulated order only if the engine currently says TRADE and the risk limits
  and emergency stop allow it.
- **Portfolio:** equity curve, drawdown, daily P&L, win rate, profit factor, fees, capital at risk, the order lifecycle
  and rejection reasons, exposure by asset and event, and attribution by strategy version, asset, entry price, side and
  settlement hour. Open and settled positions and the full order audit trail are below.
- **Alerts:** persistent history of every notification (filter by kind, class or ticker; click a row for the full
  text), including which channels delivered it.
- **Research:**
  - the historical lockbox seal;
  - pre-registered hypotheses (drafts until you approve them);
  - X0 diagnosis evidence;
  - the Stage 2 model comparisons (volatility lab, calibration, market calibration, incremental information, winner's
    curse, backtests, SPA, acceptance detail).
- **Storage:** archive budget (6 GB), free-space floor (15 GB), collection level, rotation and approval-gated retention.
- **Settings:** notification channels, sensitivity, categories, spam controls, quiet hours, monitored assets, chart
  defaults, paper risk limits (daily loss limit adjustable; other caps tighten-only), display, and storage status.

## 4. Telegram alerts (mobile)

1. In Telegram open **@BotFather**, send `/newbot`, and copy the token.
2. Dashboard → **Settings → Telegram**: paste the token and press **Save**.
   - It is stored only in `data/secrets.json` (mode 600) on this Mac, never shown again, and never sent to the browser.
3. Open your new bot in Telegram and press **Start**.
4. Press **Detect my chat**, then **Send test to Telegram**. The result says "delivered ✓" or shows Telegram's error.

**Alert contents:**
- class and contract (title and ticker), side and entry/ask, expiry and minutes left;
- model vs market probability, conservative net edge after fees (or a note that it isn't executable), and liquidity and
  spread;
- strategy, why it was flagged, cautions, related strikes, snapshot time, and a dashboard link.

**Spam control:**
- an alert is sent only after the signal persists for 20 s;
- one alert per contract and side, with re-alerts only on a ≥ 1¢ improvement after a 15-minute cooldown;
- "no longer valid" notices only after 60 s, grouped per event;
- event grouping, a 12-alert hourly cap, and quiet hours (in-app only);
- alerts expire at contract close.

All of these can be changed in Settings. Sensitivity presets only *filter*; they can never create a trade the engine
rejects.

**Delivery limits:** alerts come from the backend, so Telegram works with the browser closed. **No alert can be sent
while this Mac is asleep or offline, or while the backend is stopped.** Desktop browser notifications additionally need
an open dashboard tab and the "browser alerts" toggle.

**From your phone.** The dashboard (`localhost:3100`) is only reachable on this Mac, so alert links open there.
On the phone, use the bot commands below. The bot obeys **only your configured chat**, every command is audit-logged,
and it cannot trade, size, approve orders, change risk limits or storage, or enable real money.

| Command | What it does |
|---|---|
| `/best` | The single strongest contract passing ALL current filters, in the full top-opportunity layout — or "No qualifying opportunities" |
| `/confidence` | How signal confidence is determined (and why it is not a win probability) |
| `/top` | Most interesting contracts: tier and side, confidence, entry, model vs market, conservative edge, minutes left, Kalshi link |
| `/why TICKER` | Full alert-style explanation for one contract, including the confidence criteria |
| `/frequency low\|normal\|high` | Alert pace: 30 min / 4 per h · 15 min / 12 per h · 5 min / 30 per h |
| `/status` | Market scanner · Notifications · Paper execution · Daily loss limit · Research validation |
| `/alerts` | The last 8 alerts |
| `/sensitivity [conservative\|balanced\|exploratory]` | Show or change alert sensitivity (alert filtering only) |
| `/watchlist on\|off` | Research-watchlist alerts |
| `/mute [minutes]` · `/unmute` | Silence Telegram (default 60 min; critical alerts still sent). Alerts are still recorded in-app |
| `/help` | The command list |

**High-selectivity mode (default: `strict`).** Telegram is the only push channel, and by default it receives only
**top opportunities**, plus critical warnings. News, price moves, fills, watchlist items and other warnings stay in
the dashboard alert center. You can push more categories per item in Settings.

A contract becomes a top opportunity only if **all** of the following hold:
- the analysis engine says TRADE (fresh official data, fees, executable depth, uncertainty margin);
- conservative edge ≥ 3¢; spread ≤ 2¢; depth ≥ 20; model uncertainty ≤ 3%;
- at least 20 minutes to close; quote no older than 10 s;
- entry at least 70¢ (no longshots);
- no news, volatile-regime or contrary-order-flow risk;
- signal confidence at least MEDIUM;
- the asset has **out-of-sample evidence** that the model carries information beyond Kalshi's price. That is XRP and
  HYPE today; BTC, ETH and SOL are excluded.

**Pacing:**
- at most one alert per settlement outcome (same asset and close time);
- best-ranked first, by conservative edge × confidence, damped by spread and uncertainty;
- at most 3 alerts per hour, with a 30-minute per-contract cooldown;
- **nothing is sent when nothing qualifies**.

Every screened candidate, sent or rejected, is recorded with the reason (`strategy_outputs`, strategy `alert_screen`).

Telegram commands: `/best` shows the strongest qualifying contract, or "No qualifying opportunities", and
`/confidence` explains the classification.

**Alerts are independent of paper trading.** Two separate systems decide:

1. **Paper execution:** the real risk manager, with daily loss, exposure caps and the emergency stop. It alone
   authorizes simulated orders.
2. **Analysis and alerts:** the same data, liquidity, fee and uncertainty gates, but independent of the paper
   account.

When the daily loss limit is reached, or automatic entries are paused:
- paper orders stop;
- scanning, ranking, EXPERIMENTAL / WATCHLIST alerts and the `/top` list continue;
- every alert's **PAPER STATUS** line says so;
- the would-have-traded signals are recorded as `A1.1_unexecuted_signal`.

A stale feed or a wide spread is never reported as an account block.

**What an opportunity alert contains:**
- **Contract:** asset, contract title, ticker and direction (YES/NO); expiry and minutes left.
- **Trading values:** entry (best ask) and limit price; model, market-implied and break-even probabilities; net edge
  (point and conservative) per contract; return on capital at risk; fees and slippage; liquidity and spread;
  illustrative size and maximum loss under the paper risk limits.
- **Confidence:** HIGH, MEDIUM, LOW or INSUFFICIENT DATA, always "UNVALIDATED".
- **Context:** a plain-English *why*, with supporting and opposing factors; the recommendation; A-1.1's track record;
  cautions; and paper status.
- **Links:** a tappable **official Kalshi event link**, plus a dashboard link (this Mac only).

WATCHLIST alerts are explicitly marked **NOT EXECUTABLE**, with the reason.

**Kalshi links** have the form `https://kalshi.com/markets/{series}/{slug}/{event}`, built from the API's series and
event tickers. The pattern was verified in a browser for all five assets, and kalshi.com corrects the slug if it ever
changes. The page lists every strike of the event: pick the one named in the alert. If identifiers are missing, the
alert shows the ticker instead of guessing a URL.

**Confidence** rates the *quality of the signal*, not the chance of winning. It combines:
- model uncertainty and ensemble agreement;
- data freshness, spread and liquidity;
- the conservative margin;
- news and volatility;
- the Stage 2.5 longshot and late-entry lessons.

It is then capped by the asset's out-of-sample record. Today that is at most LOW for BTC, ETH and SOL, and at most
MEDIUM for XRP and HYPE. The exact criteria are in `backend/kqt/confidence.py`, and `/why TICKER` shows each point.

**Alert lifecycle:**
- **[EXPERIMENTAL]** (or [WATCHLIST]) when a candidate has passed your filters for 20 s.
- **IMPROVED** when its conservative edge rises by at least 1¢ after the 15-min cooldown.
- **NO LONGER VALID** after 60 s of failing, stating the failing filter or engine reason.
- **EXPIRED** when it falls inside your minimum time-to-close.

Experimental alerts include A-1.1's live paper track record.

Optional Discord: paste a webhook URL in Settings.

## 5. Paper trading

- The **A-1.1** model is an **unvalidated control strategy**. Its automatic paper entries are **paused** (Settings →
  A-1.1 baseline paper trading). It still forecasts every contract, and its would-be entries are recorded as
  `A1.1_paused_entry` in `strategy_outputs` for comparison. Manual paper trades from the Inspector remain available and
  still pass every engine and risk gate.
- The **risk limits** apply: per position $25 and per event $200 (Settings can only tighten these), and a **daily
  loss limit you set in Settings** (1 to the paper capital; default $200; resets 00:00 UTC), plus the emergency
  stop. The Telegram bot cannot change risk limits.
- **Fills** are taker IOC orders after 500 ms latency, against the displayed book only.
- **New experimental strategies** run in shadow mode and never place orders.

## 6. Research rules

- Frozen acceptance criteria v1 (`config/stage2_acceptance.json`) are binding and unchanged.
- The historical lockbox (2026-10-24 → 11-23) is **sealed**. The database permits exactly one opening, only for frozen
  hypotheses, and only with your approval.
- Hypotheses `config/hypotheses/H1–H5.json` are **drafts**. Freezing them (X2) needs your approval.
- A nightly incremental backfill (~04:30 local) keeps quote history from ageing out of Kalshi's historical window. It
  runs only while the storage guard allows backfills, and never overlaps another backfill.
