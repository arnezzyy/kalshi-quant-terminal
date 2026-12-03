import numpy as np

from kqt.research import evaluation as E
from kqt.research import signals as S


def test_macro_event_study_detects_elevated_vol():
    rng = np.random.default_rng(0)
    n = 60 * 24 * 120
    ts = (np.arange(n) + 27_000_000) * 60000
    r = rng.normal(0, 1e-4, n)
    events = [int(ts[0] + (14 + 21 * k) * 86_400_000) for k in range(5)]
    for e in events:
        i = np.searchsorted(ts, e)
        r[i - 5: i + 30] *= 3                                     # 3× vol around releases
    close = 100 * np.exp(np.cumsum(r))
    res = S.macro_event_study(ts, close, events)
    assert res["n_events"] >= 4 and res["ci"][0] > 1.2


def test_macro_event_study_no_effect_when_none():
    rng = np.random.default_rng(1)
    n = 60 * 24 * 120
    ts = (np.arange(n) + 27_000_000) * 60000
    close = 100 * np.exp(np.cumsum(rng.normal(0, 1e-4, n)))
    events = [int(ts[0] + (14 + 7 * k) * 86_400_000) for k in range(12)]
    res = S.macro_event_study(ts, close, events)
    assert res["ci"][0] < 1 < res["ci"][1]


def test_incremental_feature_test_detects_real_signal_and_ignores_noise():
    rng = np.random.default_rng(2)
    n_ev, k = 800, 10
    mid = rng.uniform(0.05, 0.95, n_ev * k)
    sig = rng.normal(0, 1, n_ev * k)
    truth = 1 / (1 + np.exp(-(np.log(mid / (1 - mid)) + 0.6 * sig)))
    y = (rng.random(len(mid)) < truth).astype(float)
    Q = {"mid": mid, "p_model": mid, "y": y, "cluster": np.repeat([f"e{i}" for i in range(n_ev)], k),
         "decision_ts": np.repeat(np.arange(n_ev) * 3_600_000, k)}
    folds = E.walk_forward(0, n_ev * 3_600_000, train_days=12, val_days=2, test_days=3, step_days=3, lockbox_days=1)["folds"]
    real = S.incremental_feature_test(Q, {"sig": sig}, folds, B=300)
    noise = S.incremental_feature_test(Q, {"noise": rng.normal(0, 1, len(mid))}, folds, B=300)
    assert real["delta_logloss_ci"]["lo"] > 0
    assert noise["delta_logloss_ci"]["lo"] < 0.002


def test_strike_direction():
    P = {"strike_type": np.array(["greater", "less", "between", "between"]), "floor": np.array([1, np.nan, 10, 0.0]),
         "cap": np.array([np.nan, 2, 12, 2]), "s0": np.array([5, 5, 5, 5.0])}
    assert list(S.strike_direction(P)) == [1, -1, 1, -1]
