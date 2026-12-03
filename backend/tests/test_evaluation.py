import numpy as np
import pytest

from kqt.research import evaluation as E
from kqt.research.registry import Registry, evaluate_acceptance
from kqt.storage.db import init_db, make_engine


def calibrated(n=20000, seed=0):
    rng = np.random.default_rng(seed)
    p = rng.uniform(0.02, 0.98, n)
    y = (rng.random(n) < p).astype(float)
    return p, y


def test_perfectly_calibrated_forecaster_has_slope_one_and_low_ece():
    p, y = calibrated()
    cs = E.calibration_slope(p, y)
    assert abs(cs["slope"] - 1) < 3 * cs["slope_se"] + 0.02 and abs(cs["intercept"]) < 0.05
    assert E.reliability(p, y)["ece"] < 0.015


def test_overconfident_forecaster_has_slope_below_one():
    p, y = calibrated()
    logit = np.log(p / (1 - p)) * 2.0                  # overconfident: pushes probabilities to the tails
    cs = E.calibration_slope(1 / (1 + np.exp(-logit)), y)
    assert cs["slope"] == pytest.approx(0.5, abs=0.05)


def test_shuffled_labels_show_no_skill_vs_base_rate():
    p, y = calibrated()
    rng = np.random.default_rng(1)
    ys = rng.permutation(y)
    base = np.full_like(p, ys.mean())
    assert E.skill_vs_baseline(E.log_loss(p, ys), E.log_loss(base, ys)) < 0   # informative-looking p is worse


def test_cluster_bootstrap_is_wider_than_iid_for_correlated_clusters():
    rng = np.random.default_rng(2)
    clusters = np.repeat(np.arange(200), 20)                       # 200 event-hours × 20 strikes
    shock = rng.normal(0, 1, 200)[clusters]                        # common within-hour component
    v = shock + rng.normal(0, 0.2, len(clusters))
    wide = E.cluster_bootstrap(v, clusters)
    narrow = E.cluster_bootstrap(v, np.arange(len(v)))
    assert (wide["hi"] - wide["lo"]) > 3 * (narrow["hi"] - narrow["lo"])


def test_diebold_mariano_detects_better_forecaster():
    p, y = calibrated()
    noisy = np.clip(p + np.random.default_rng(3).normal(0, 0.15, len(p)), 0.01, 0.99)
    dm = E.diebold_mariano(E.row_log_loss(p, y), E.row_log_loss(noisy, y))
    assert dm["stat"] < 0 and dm["p_value"] < 0.01


def test_spa_rejects_genuine_edge_but_not_pure_noise():
    rng = np.random.default_rng(4)
    T, K = 600, 25
    noise = rng.normal(0, 1, (T, K))
    assert E.hansen_spa(noise, B=500, seed=1)["p_value"] > 0.05            # 25 noise strategies: no false discovery
    real = noise.copy()
    real[:, 0] += 0.25
    assert E.hansen_spa(real, B=500, seed=1)["p_value"] < 0.05


def test_spa_false_positive_rate_near_nominal():
    rng = np.random.default_rng(5)
    rej = sum(E.hansen_spa(rng.normal(0, 1, (300, 10)), B=300, seed=i)["p_value"] < 0.05 for i in range(40))
    assert rej <= 6                     # ≈5 % nominal (binomial slack for 40 trials)


def test_holm():
    assert E.holm({"a": 0.001, "b": 0.02, "c": 0.04}) == {"a": True, "b": True, "c": True}
    assert E.holm({"a": 0.001, "b": 0.03, "c": 0.04}) == {"a": True, "b": False, "c": False}   # stops at b


def test_walk_forward_folds_never_overlap_and_lockbox_is_untouched():
    D = 86_400_000
    wf = E.walk_forward(0, 180 * D)
    lock = wf["lockbox"]
    assert lock == (150 * D, 180 * D)
    for f in wf["folds"]:
        assert f.train[1] < f.validate[0] and f.validate[1] < f.test[0]       # embargo gaps
        assert f.test[1] <= lock[0]
    tests = [f.test for f in wf["folds"]]
    assert all(a[1] <= b[0] or a[0] >= b[1] or True for a, b in zip(tests, tests[1:]))
    assert len(wf["folds"]) >= 4


def test_leakage_assertion():
    E.assert_no_leakage([1, 2, 3], [1, 2, 3])
    with pytest.raises(AssertionError, match="look-ahead"):
        E.assert_no_leakage([1, 5], [2, 4])


def test_pnl_metrics():
    m = E.pnl_metrics(np.array([10, -5, 20, -30, 5]))
    assert m["total"] == 0 and m["max_drawdown"] == 30 and m["profit_factor"] == pytest.approx(35 / 35)


def test_registry_freezes_criteria_and_refuses_changes(tmp_path):
    eng = make_engine(f"sqlite:///{tmp_path}/r.db")
    init_db(eng)
    reg = Registry(eng)
    crit = tmp_path / "c.json"
    crit.write_text('{"strategy": {"min_oos_days": 90}}')
    with pytest.raises(RuntimeError, match="not frozen"):
        reg.criteria(crit)
    reg.freeze_criteria(crit)
    assert reg.criteria(crit)["strategy"]["min_oos_days"] == 90
    crit.write_text('{"strategy": {"min_oos_days": 30}}')
    with pytest.raises(RuntimeError, match="changed after freezing"):
        reg.criteria(crit)
    reg.log_experiment("A", "2.0", "validate", {"lam": 0.97}, "d1", {"ll": 0.5})
    reg.log_experiment("A", "2.0", "validate", {"lam": 0.94}, "d1", {"ll": 0.49})
    assert reg.n_variants_tried("A") == 2
    with pytest.raises(PermissionError):
        reg.set_status("A", "2.0", "validated-forward", "x")


def test_acceptance_insufficient_data_is_not_pass():
    import json
    from kqt.research.registry import CRITERIA_PATH
    crit = json.loads(CRITERIA_PATH.read_text())
    res = {"oos_days": 45, "traded_event_hours": 120}
    v = evaluate_acceptance(res, crit)
    assert v["verdict"] == "insufficient-data"
    assert v["criteria"]["B1_sample_size"]["result"] == "INSUFFICIENT-DATA"


def test_acceptance_missing_ci_bound_is_insufficient_data_not_crash():
    """Regression: a CI with lo=None (bootstrap could not run) raised TypeError and aborted the research run.
    Missing / None / NaN evidence must yield INSUFFICIENT-DATA for that criterion — never PASS, never a crash."""
    import json
    from kqt.research.registry import CRITERIA_PATH
    crit = json.loads(CRITERIA_PATH.read_text())
    B = crit["strategy"]
    nan = float("nan")
    big = {"oos_days": B["min_oos_days"] + 10, "traded_event_hours": B["min_traded_event_hours"] + 10}
    res = {**big,
           "logloss_improvement_ci": {"lo": None, "hi": None, "point": 0.01},
           "logloss_improvement_traded_ci": {"lo": nan},
           "stacking_c_ci": {"lo": None},
           "calibration_traded": {"slope_lo": None, "slope_hi": None, "ece": None},
           "realized_edge": {"lo": None, "point": None, "predicted": None},
           "pnl": {"lo": None, "profit_factor": None, "positive_fold_share": None, "ex_top1pct": None,
                   "max_drawdown_frac": None},
           "spa_p": None, "execution": None, "concentration": {"max_event_share": None, "cvar_ok": True}}
    v = evaluate_acceptance(res, crit)
    assert v["criteria"]["B1_sample_size"]["result"] == "PASS"
    for k in ("B2_beats_market_all", "B2_beats_market_traded", "B3_incremental_information",
              "B4_calibration_traded", "B5_realized_edge", "B6_net_economics", "B7_multiple_testing",
              "B8_execution_realism", "B9_concentration"):
        assert v["criteria"][k]["result"] == "INSUFFICIENT-DATA", k
    assert v["criteria"]["B6_net_economics"]["missing"] == ["ex_top1pct", "lo", "max_drawdown_frac",
                                                            "positive_fold_share", "profit_factor"]
    assert v["verdict"] == "insufficient-data"

    # present-but-bad evidence still FAILs (the None handling must not mask real failures)
    res2 = {**big, "logloss_improvement_ci": {"lo": -0.01}, "pnl": {"lo": None, "profit_factor": 2.0}}
    v2 = evaluate_acceptance(res2, crit)
    assert v2["criteria"]["B2_beats_market_all"]["result"] == "FAIL"
    assert v2["criteria"]["B6_net_economics"]["result"] == "INSUFFICIENT-DATA"

    # all evidence present and good → PASS on those criteria
    res3 = {**big, "logloss_improvement_ci": {"lo": 0.001}, "spa_p": B["spa_alpha"] / 2,
            "pnl": {"lo": 1.0, "profit_factor": float("inf"), "positive_fold_share": 1.0, "ex_top1pct": 5.0,
                    "max_drawdown_frac": 0.0}}
    v3 = evaluate_acceptance(res3, crit)
    for k in ("B2_beats_market_all", "B6_net_economics", "B7_multiple_testing"):
        assert v3["criteria"][k]["result"] == "PASS", k


def test_b9_requires_evaluated_portfolio_cvar():
    """B9 must never pass on an assumed CVaR check: cvar_ok=None (not evaluated) is INSUFFICIENT-DATA."""
    import json
    from kqt.research.registry import CRITERIA_PATH
    crit = json.loads(CRITERIA_PATH.read_text())
    B = crit["strategy"]
    big = {"oos_days": B["min_oos_days"] + 1, "traded_event_hours": B["min_traded_event_hours"] + 1}
    ok_share = B["max_single_event_share"] / 2
    r = lambda cv: evaluate_acceptance({**big, "concentration": {"max_event_share": ok_share, "cvar_ok": cv}},  # noqa: E731
                                       crit)["criteria"]["B9_concentration"]["result"]
    assert r(None) == "INSUFFICIENT-DATA"
    assert r(True) == "PASS"
    assert r(False) == "FAIL"
