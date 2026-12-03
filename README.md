# Kalshi Quant Terminal

![Charts page: the official CF Benchmarks settlement index with moving averages, VWAP, the contract strike and a ±1σ band, next to a four-model probability ensemble compared with the market price](docs/images/settlement-benchmark-chart.jpg)

> **How to run and use the workstation:** see [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md). Real-money trading is disabled.

A research and paper-trading workstation for Kalshi's **hourly crypto markets** (BTC, ETH, SOL, XRP, HYPE).
It finds the live hourly contracts and prices each one against the official settlement rule: the 60-second simple
average of the CF Benchmarks Real-Time Index before the close. It then ranks opportunities by conservative,
fee-adjusted expected value and paper-trades them against real observed order books.

> **Status: Stage 1 (live scanner + paper trading).** Real-money execution is **hard-disabled in code**
> (`Settings.live_trading_enabled` always returns `False`, and `KalshiREST.create_order` raises). No strategy is
> validated yet. Validation is Stage 2.

## Architecture

```
backend/  Python 3.12 · FastAPI · asyncio · NumPy/SciPy/arch · SQLAlchemy (SQLite WAL, Postgres-ready)
  kqt/kalshi/        RSA-PSS auth, REST client (token bucket, backoff), WS client (seq/gap recovery)
  kqt/marketdata/    order books (YES/NO conversion), CF benchmark store, Coinbase reference, volatility
  kqt/strategies/    A digital pricing · B mispricing · C cross-strike · D microstructure · E momentum features
  kqt/news/          RSS ingestion, dedupe, time verification, news-risk filter (Strategy F, risk-only)
  kqt/decision/      THE unified decision engine + Kalshi fee model
  kqt/risk/          hard limits + emergency stop
  kqt/paper/         live-market paper trading (documented fill model)
  kqt/notify/        browser (WS push) + Telegram, dedupe/expiry
  kqt/storage/       dataset schema, batched archiver, integrity checks, book replay
  kqt/service.py     orchestration of all background workers
frontend/ Next.js 16 · TypeScript · Tailwind 4 · TradingView Lightweight Charts v5
  Overview · Charts · Scanner · Strategy Inspector · News · Portfolio · Backtest Lab (Stage 2)
docs/     data schema, paper fill model, strategy research notes, progress checklist, stage reports
```

## Setup (macOS)

Prerequisites: Python 3.12+ and Node 20+ (tested on Python 3.12.1 and Node 24).

```bash
cd ~/Dev/kalshi-quant-terminal
cp .env.example .env                  # already done if you followed the build session
# Put your Kalshi API private keys here (gitignored, chmod 700 folder):
#   keys/kalshi-prod.pem   keys/kalshi-demo.pem
# and fill KALSHI_PROD_KEY_ID / KALSHI_DEMO_KEY_ID in .env
# Optional: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID

./scripts/run_backend.sh              # http://127.0.0.1:8000  (creates backend/.venv on first run)
./scripts/run_frontend.sh             # http://localhost:3100  (npm install on first run)
./scripts/test.sh                     # pytest + frontend typecheck
```

The dashboard runs on **port 3100** because port 3000 is used by another project on this machine.

### What works with and without credentials

| Feature | No keys | With keys |
|---|---|---|
| Hourly market discovery, contract rules, rollover | ✅ public REST | ✅ |
| Order books | REST polling of near-the-money contracts (fallback) | ✅ WS `orderbook_delta` for every contract |
| Official CF Benchmarks index (`cfbenchmarks_value`) | ❌ (**signals suppressed**) | ✅ |
| Model probabilities, decisions, paper trades | suppressed: `BENCHMARK_UNAVAILABLE` | ✅ |
| Coinbase reference price, VWAP, vol warm start | ✅ (reference only) | ✅ |
| News, notifications | ✅ | ✅ |
| Account balance check (read-only) | — | ✅ `GET /portfolio/balance` |

Exchange prices are **never** substituted for the official settlement benchmark.

## Safety

- Credentials stay server-side. `public_view()` never returns key IDs, and `keys/` and `.env` are gitignored.
- Stage 1 sends no orders to Kalshi, in any mode.
- The emergency stop (dashboard button or `POST /api/killswitch`) blocks new orders and cancels pending
  paper orders. It cannot reverse executed trades.
- Every decision, paper order, fill, settlement, notification, config version and feed event is archived.

## Useful endpoints

`/api/status` · `/api/markets` · `/api/opportunities` · `/api/inspect/{ticker}` · `/api/chart/{ticker}` ·
`/api/news` · `/api/paper/{summary,positions,orders}` · `/api/integrity` · `/api/audit` ·
`/api/history/decisions` · `POST /api/paper/trade` · `POST /api/killswitch` · `WS /ws`

See `docs/STAGE1_REPORT.md` for what is verified and what is still pending.
