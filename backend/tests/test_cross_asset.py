import numpy as np

from kqt.research import cross_asset as CA


def test_correlation_estimate_and_joint_cvar_exceeds_sum_of_independent():
    rng = np.random.default_rng(0)
    n = 60 * 24 * 30
    ts = (np.arange(n) + 27_000_000) * 60000
    common = rng.normal(0, 1e-4, n)
    closes = {a: 100 * np.exp(np.cumsum(0.8 * common + 0.6 * rng.normal(0, 1e-4, n))) for a in ("BTC", "ETH", "SOL")}
    names, C = CA.horizon_return_corr(closes, {a: ts for a in closes}, int(ts[-1]))
    assert set(names) == {"BTC", "ETH", "SOL"} and np.all(C[np.triu_indices(3, 1)] > 0.5)
    s0 = {a: 100.0 for a in names}
    sig = {a: 3e-4 for a in names}
    joint = CA.joint_settlement_samples(names, C, s0, sig, 1800.0, n=40000)
    indep = CA.joint_settlement_samples(names, np.eye(3), s0, sig, 1800.0, n=40000, seed=1)
    # same long-YES-above-100.3 bet on every asset: correlation makes the legs lose TOGETHER
    pnl = lambda S: {a: 100 * ((S[a] > 100.3).astype(float) - 0.30) for a in names}
    pj, pi = pnl(joint), pnl(indep)
    all_lose = lambda P: float(np.mean(sum(P.values()) <= -90 + 1e-9))
    assert all_lose(pj) > all_lose(pi) + 0.15
    assert np.std(sum(pj.values())) > 1.3 * np.std(sum(pi.values()))
    assert CA.portfolio_cvar(pj, alpha=0.5) > CA.portfolio_cvar(pi, alpha=0.5)


def test_no_lookahead_in_correlation_window():
    rng = np.random.default_rng(1)
    n = 60 * 24 * 20
    ts = (np.arange(n) + 27_000_000) * 60000
    c = {"A": 100 * np.exp(np.cumsum(rng.normal(0, 1e-4, n))), "B": 100 * np.exp(np.cumsum(rng.normal(0, 1e-4, n)))}
    end = int(ts[n // 2])
    _, C1 = CA.horizon_return_corr(c, {"A": ts, "B": ts}, end, lookback_min=60 * 24 * 5)
    c2 = {k: v.copy() for k, v in c.items()}
    c2["B"][n // 2:] = c2["A"][n // 2:]                      # future made perfectly correlated
    _, C2 = CA.horizon_return_corr(c2, {"A": ts, "B": ts}, end, lookback_min=60 * 24 * 5)
    assert np.allclose(C1, C2)
