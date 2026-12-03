import numpy as np

from kqt.research import cheap_vs_underpriced as C
from kqt.research import evaluation as E
from kqt.research.panel import ln_params_no_obs, prob_yes, taker_fee_per_contract
from kqt.strategies.digital import WindowState, prob_avg_above


def test_vectorised_pricing_matches_live_model():
    s0, sig, T = 100.0, 3e-4, 1800.0
    mu, sl = ln_params_no_obs(np.array([s0]), np.array([sig]), np.array([T]))
    for K in (99.0, 100.0, 101.2):
        live = prob_avg_above(WindowState(s0, 0, int(T * 1000), 0.0, 0), sig, K)
        vec = prob_yes(mu, sl, np.array(["greater"]), np.array([K]), np.array([np.nan]))[0]
        assert abs(live - vec) < 1e-9


def test_fee_per_contract_matches_official_table():
    assert taker_fee_per_contract(np.array([0.50]), 100)[0] == 0.0175 or abs(taker_fee_per_contract(np.array([0.50]), 100)[0] - 0.0175) < 1e-9
    assert abs(taker_fee_per_contract(np.array([0.05]), 100)[0] - 0.0034) < 1e-9


def synth(n_events=600, strikes=12, model_info=0.0, seed=0):
    """Market mid = true prob + noise; model = market + model_info·(truth − market) + own noise."""
    rng = np.random.default_rng(seed)
    rows = {k: [] for k in ("mid", "p_model", "y", "cluster", "decision_ts", "bid", "ask")}
    for e in range(n_events):
        common = rng.normal(0, 1)
        z = np.linspace(-2, 2, strikes)
        truth = 1 / (1 + np.exp(-(z + 0.3 * common)))
        mkt = 1 / (1 + np.exp(-(z + rng.normal(0, 0.4, strikes))))
        model = 1 / (1 + np.exp(-(C.logit(mkt) + model_info * (C.logit(truth) - C.logit(mkt)) + rng.normal(0, 0.4, strikes))))
        y = (rng.random(strikes) < truth).astype(float)
        rows["mid"].append(mkt); rows["p_model"].append(model); rows["y"].append(y)
        rows["cluster"].append(np.full(strikes, f"E{e}")); rows["decision_ts"].append(np.full(strikes, e * 3_600_000))
        rows["bid"].append(np.clip(mkt - 0.01, 0.01, 0.98)); rows["ask"].append(np.clip(mkt + 0.01, 0.02, 0.99))
    return {k: np.concatenate(v) for k, v in rows.items()}


def test_noise_model_has_no_incremental_information():
    Q = synth(model_info=0.0)
    D = 86_400_000
    folds = E.walk_forward(0, 600 * 3_600_000, train_days=10, val_days=2, test_days=3, step_days=3, lockbox_days=1)["folds"]
    r = C.incremental_information(Q, folds, B=200)
    assert r["c_ci"]["lo"] < 0.15                    # c not reliably positive
    assert r["logloss_improvement_ci"]["lo"] <= 0.002


def test_informative_model_is_detected():
    Q = synth(model_info=0.8)
    folds = E.walk_forward(0, 600 * 3_600_000, train_days=10, val_days=2, test_days=3, step_days=3, lockbox_days=1)["folds"]
    r = C.incremental_information(Q, folds, B=200)
    assert r["c_ci"]["lo"] > 0.2 and r["logloss_improvement_ci"]["lo"] > 0


def test_winners_curse_shows_realized_edge_below_predicted_for_noise_model():
    Q = synth(model_info=0.0, n_events=1500)
    r = C.selection_test(Q, min_edge=0.03)
    assert r["predicted_edge"] > 0.03
    assert r["realized_edge_ci"]["point"] < 0.3 * r["predicted_edge"]     # most "edge" was model noise


def test_market_calibration_buckets():
    rng = np.random.default_rng(1)
    mid = rng.uniform(0.01, 0.99, 20000)
    y = (rng.random(20000) < mid).astype(float)
    tab = C.market_calibration(mid, y)
    assert all(abs(t["freq_minus_mid"]) < 0.05 for t in tab)


def test_vectorised_pricing_mixed_strike_types_match_live_model():
    from kqt.strategies.digital import prob_condition_ln
    s0 = np.array([100.0, 100.0, 100.0, 50.0])
    sig = np.array([3e-4, 2e-4, 3e-4, 4e-4])
    T = np.array([1800.0, 900.0, 3600.0, 300.0])
    st = np.array(["greater", "less", "between", "greater"])
    lo = np.array([100.5, np.nan, 99.0, 50.1])
    hi = np.array([np.nan, 99.5, 101.0, np.nan])
    mu, sl = ln_params_no_obs(s0, sig, T)
    vec = prob_yes(mu, sl, st, lo, hi)
    for i in range(4):
        ws = WindowState(s0[i], 0, int(T[i] * 1000), 0.0, 0)
        live = prob_condition_ln(ws, sig[i], st[i], None if np.isnan(lo[i]) else lo[i], None if np.isnan(hi[i]) else hi[i])
        assert abs(vec[i] - live) < 1e-9
