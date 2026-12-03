import numpy as np

from kqt.research import vol as V
from kqt.research.evaluation import diebold_mariano


def garch_minutes(n=40_000, seed=0, omega=2e-9, a=0.08, b=0.9):
    """Synthetic 1-minute log-price with GARCH(1,1) variance (known truth) and a 1 s RV per minute."""
    rng = np.random.default_rng(seed)
    v = omega / (1 - a - b)
    r = np.empty(n)
    var = np.empty(n)
    for t in range(n):
        var[t] = v
        r[t] = np.sqrt(v) * rng.standard_normal()
        v = omega + a * r[t] ** 2 + b * v
    close = 100 * np.exp(np.cumsum(r))
    ts = (np.arange(n) + 28_000_000) * 60000      # minute-aligned
    rv1s = var * (1 + 0.1 * rng.standard_normal(n)) ** 2
    return V.to_grid(ts, close, rv1s), var


def test_decision_points_and_targets_are_point_in_time():
    s, _ = garch_minutes(5000)
    idx, hz = V.decision_points(s)
    assert set(np.unique(hz)) == {60, 30, 15, 5}
    assert np.all(idx + hz < len(s.close))
    y = V.targets(s, idx, hz)
    assert np.all(y >= 0)


def test_forecasts_use_only_past_data():
    s, _ = garch_minutes(5000)
    idx, hz = V.decision_points(s)
    base = V.f_rv_k(s, idx, 1, 60)
    s2 = V.Series(s.minute_ts, s.close.copy(), s.rv1s.copy(), s.valid)
    i = idx[len(idx) // 2]
    s2.close[i + 1:] *= 1.5                              # change the FUTURE only
    after = V.f_rv_k(s2, idx, 1, 60)
    k = np.searchsorted(idx, i)
    assert np.allclose(base[: k + 1], after[: k + 1])    # forecasts up to i unchanged


def test_true_variance_beats_flat_forecast_under_qlike():
    s, var = garch_minutes()
    idx, hz = V.decision_points(s)
    y = V.targets(s, idx, hz)
    true_f = np.array([var[i + 1: i + 1 + h].mean() for i, h in zip(idx, hz)])
    flat = np.full(len(idx), y.mean())
    dm = diebold_mariano(V.qlike_rows(y, true_f), V.qlike_rows(y, flat))
    assert dm["stat"] < 0 and dm["p_value"] < 0.05


def test_garch_horizon_path_tracks_truth_and_is_unbiased():
    s, var = garch_minutes()
    idx, hz = V.decision_points(s)
    y = V.targets(s, idx, hz)
    train_end = len(s.close) // 2
    f, params = V.f_garch_path(s, idx, hz, train_end, k=5)
    test = idx >= train_end
    sc = V.score(y[test], f[test])
    assert 0.8 < sc["bias_ratio"] < 1.25
    flat = V.score(y[test], np.full(test.sum(), y[~test].mean()))
    assert sc["qlike"] < flat["qlike"]


def test_har_fits_and_predicts_positive_levels():
    s, var = garch_minutes()
    idx, hz = V.decision_points(s)
    y = V.targets(s, idx, hz)
    X = V.har_features(s, idx)
    ok = np.all(np.isfinite(X), 1) & (X.min(1) > 0)
    pred, beta = V.fit_har(X[ok][: ok.sum() // 2], y[ok][: ok.sum() // 2])
    p = pred(X[ok][ok.sum() // 2:])
    assert np.all(p > 0) and 0.6 < y[ok][ok.sum() // 2:].mean() / p.mean() < 1.6


def test_seasonal_factor_shrinks_toward_one():
    how = np.repeat(np.arange(168), 3)
    fac = V.fit_seasonal(how, np.full(len(how), 2.0), np.ones(len(how)), shrink=200)
    assert np.all((fac > 1) & (fac < 1.05))               # 3 obs per hour → heavily shrunk
