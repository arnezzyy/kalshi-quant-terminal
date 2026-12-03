from decimal import Decimal

import numpy as np

from kqt.research.backtest import BTConfig, run_tier_q, summarize
from kqt.research.portfolio import select_event


def panel(n_events=60, mispricing=0.0, seed=0):
    """Each event: 5 'greater' strikes. Market mid = truth − mispricing on YES; outcome drawn from truth."""
    rng = np.random.default_rng(seed)
    rows = {k: [] for k in ("ticker", "event", "series", "strike_type", "floor", "cap", "bid", "ask", "close_ts",
                            "y", "p_model", "cluster", "decision_ts")}
    quotes = {}
    for e in range(n_events):
        close = (e + 1) * 3_600_000 + 10**12
        dec = close - 30 * 60_000
        for k, truth in enumerate((0.15, 0.3, 0.5, 0.7, 0.85)):
            mid = max(0.02, truth - mispricing)
            t = f"E{e}-T{k}"
            rows["ticker"].append(t); rows["event"].append(f"E{e}"); rows["series"].append("KXBTCD")
            rows["strike_type"].append("greater"); rows["floor"].append(100.0 + k); rows["cap"].append(np.nan)
            rows["bid"].append(mid - 0.01); rows["ask"].append(mid + 0.01); rows["close_ts"].append(close)
            rows["y"].append(int(rng.random() < truth)); rows["p_model"].append(truth); rows["cluster"].append(f"E{e}")
            rows["decision_ts"].append(dec)
            quotes[(t, dec)] = (mid + 0.01, mid - 0.01, 40, dec + 60_000)
    Q = {k: np.array(v, dtype=object if k in ("ticker", "event", "series", "strike_type", "cluster") else float)
         for k, v in rows.items()}
    for k in ("close_ts", "decision_ts", "y"):
        Q[k] = Q[k].astype(np.int64)
    return Q, lambda tk, ts: quotes.get((tk, ts))


def test_backtest_uses_live_decide_and_finds_no_trades_when_fairly_priced():
    Q, nq = panel(mispricing=0.0)
    res = run_tier_q(Q, nq, "BTC", cfg=BTConfig(uncertainty=0.01))
    assert len(res.trades) == 0                           # spread + fees + uncertainty margin: NO TRADE


def test_backtest_profits_from_genuine_mispricing_and_respects_caps():
    Q, nq = panel(mispricing=0.10, n_events=200)
    res = run_tier_q(Q, nq, "BTC", cfg=BTConfig(uncertainty=0.01))
    s = summarize(res)
    assert s["trades"] > 100 and s["total"] > 0
    by_event = {}
    for t in res.trades:
        by_event[t.cluster] = by_event.get(t.cluster, 0) + t.cash
    assert max(by_event.values()) <= 200.0 + 1e-6         # Stage 1 event cap binds in the backtest too
    assert all(t.qty <= 40 for t in res.trades)           # never more than traded volume / size cap


def test_no_fill_when_next_quote_moves_away():
    Q, nq = panel(mispricing=0.10, n_events=20)
    res = run_tier_q(Q, lambda tk, ts: (0.99, 0.98, 40, ts + 60_000), "BTC", cfg=BTConfig(uncertainty=0.01))
    assert len(res.trades) == 0 and res.no_fill_price_moved > 0


def test_event_selector_rejects_pure_vol_bet_but_keeps_robust_edge():
    rng = np.random.default_rng(0)
    mid = rng.normal(100, 1.0, 20000)
    lo = rng.normal(100, 0.6, 20000)       # model σ uncertain: −40 %
    hi = rng.normal(100, 1.4, 20000)       # +40 %
    # two wings priced as if σ were 0.6 → cheap only if the model's σ = 1.0 is right (a pure vol bet)
    wings = [{"strike_type": "greater", "floor": 101.5, "side": "yes", "cost": 0.03, "qty": 100},
             {"strike_type": "greater", "floor": 98.5, "side": "no", "cost": 0.03, "qty": 100}]
    assert select_event(wings, mid, lo, hi) == []
    # a contract that is cheap under every σ in the band is kept
    robust = wings + [{"strike_type": "greater", "floor": 99.0, "side": "yes", "cost": 0.55, "qty": 100}]
    assert select_event(robust, mid, lo, hi) == [2]
