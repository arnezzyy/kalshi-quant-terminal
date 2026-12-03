import numpy as np

from kqt.research import execution as X


def _fills(n=200, adverse=0.0, seed=0):
    rng = np.random.default_rng(seed)
    fills, summ = [], {}
    for i in range(n):
        t, px = 1_000_000 + i * 10_000_000, 0.4
        path = np.r_[0.41, 0.41 - adverse + rng.normal(0, 0.01, 6)]
        ts = t + np.arange(7) * 60_000
        summ[f"T{i}"] = (ts, np.clip(path, 0.01, 0.99))
        fills.append({"ticker": f"T{i}", "side": "yes", "price": px, "ts_ms": int(t), "cluster": f"E{i // 4}",
                      "payout_per_contract": float(rng.random() < 0.4)})
    return fills, summ


def test_markouts_detect_adverse_selection():
    f, s = _fills(adverse=0.05)
    m = X.markouts(f, s)
    assert m["markout_5m"]["hi"] < 0                      # price moved against our buys
    f2, s2 = _fills(adverse=0.0)
    assert X.markouts(f2, s2)["markout_5m"]["lo"] < 0.02 < 0.05


def test_tierq_vs_actual_flags_optimistic_backtest_assumption():
    f, _ = _fills()
    # Tier Q would have assumed a fill 1 cent better than achieved
    r = X.tierq_vs_actual(f, lambda tk, ts: (0.39, 0.37, 50, ts + 60_000))
    assert r["interpretation"] == "Tier Q optimistic" and abs(r["actual_minus_tierq_ci"]["point"] - 0.01) < 1e-9
    b8 = X.b8_from(X.markouts(*_fills()), r, haircut=0.0)
    assert not b8["tier_d_consistent"]                    # optimism beyond the modelled haircut ⇒ B8 fails


def test_insufficient_when_few_fills():
    f, s = _fills(n=5)
    assert X.markouts(f, s)["markout_5m"]["insufficient"]
    assert X.b8_from(X.markouts(f, s), {"insufficient": True})["tier_d_insufficient"]
