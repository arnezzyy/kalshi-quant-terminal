import math

import numpy as np
import pytest

from kqt.strategies.digital import (N_WINDOW, WindowState, prob_avg_above, prob_condition_ln, price_contract,
                                    prob_condition_samples, simulate_average_t)

SIG = 0.0003  # per sqrt(second) ~ 53% annualized


def ws(T=1800, obs_sum=0.0, obs_count=0, s0=100.0):
    now = 1_000_000_000_000
    return WindowState(s0=s0, now_ms=now, close_ms=now + int(T * 1000), obs_sum=obs_sum, obs_count=obs_count)


def test_atm_near_half():
    p = prob_avg_above(ws(), SIG, 100.0)
    assert 0.47 < p < 0.51  # slight below-half from lognormal convexity correction


def test_monotone_in_strike():
    ps = [prob_avg_above(ws(), SIG, k) for k in np.linspace(95, 105, 21)]
    assert all(a >= b for a, b in zip(ps, ps[1:]))


def test_more_vol_pulls_otm_toward_half():
    lo = prob_avg_above(ws(), SIG, 102)
    hi = prob_avg_above(ws(), SIG * 2, 102)
    assert hi > lo


def test_complement_and_between_sum():
    w = ws()
    above = prob_condition_ln(w, SIG, "greater", 101.0, None)
    below = prob_condition_ln(w, SIG, "less", None, 101.0)
    assert above + below == pytest.approx(1.0, abs=1e-12)
    b1 = prob_condition_ln(w, SIG, "between", 99.0, 100.0)
    b2 = prob_condition_ln(w, SIG, "between", 100.0, 101.0)
    whole = prob_condition_ln(w, SIG, "between", 99.0, 101.0)
    assert b1 + b2 == pytest.approx(whole, abs=1e-9)


def test_window_fully_observed_is_deterministic():
    w = ws(T=0, obs_sum=100.5 * N_WINDOW, obs_count=N_WINDOW)
    assert prob_avg_above(w, SIG, 100.0) == 1.0
    assert prob_avg_above(w, SIG, 101.0) == 0.0


def test_inside_window_partial_average_locks_outcome():
    # 50 of 60 ticks observed at 110; strike 100; need remaining 10 ticks to average < 50 => essentially impossible
    w = ws(T=10, obs_sum=110.0 * 50, obs_count=50, s0=110.0)
    assert prob_avg_above(w, SIG, 100.0) > 0.9999


def test_tau_to_zero_converges_to_indicator():
    w = ws(T=1, obs_sum=100.2 * 59, obs_count=59, s0=100.2)
    assert prob_avg_above(w, SIG, 100.0) > 0.999
    assert prob_avg_above(w, SIG, 100.5) < 0.001


def test_closed_form_matches_gaussian_mc():
    # nu very large => t ~ normal; MC should match moment-matched closed form
    w = ws(T=600)
    avgs = simulate_average_t(w, SIG, nu=1e6, n_paths=200_000, seed=1)
    for k in (99.0, 100.0, 100.7):
        p_mc, se = prob_condition_samples(avgs, "greater", k, None)
        p_cf = prob_avg_above(w, SIG, k)
        assert abs(p_mc - p_cf) < 4 * se + 0.003


def test_averaging_reduces_dispersion_vs_point_value():
    # average over last 60s has lower variance than spot at close => OTM prob lower than spot-digital
    T = 120
    w = ws(T=T)
    k = 100.5
    p_avg = prob_avg_above(w, SIG, k)
    sd = SIG * math.sqrt(T)
    from scipy.stats import norm
    p_spot = 1 - norm.cdf((math.log(k / 100) + 0.5 * sd * sd) / sd)
    assert p_avg < p_spot


def test_price_contract_ensemble_and_uncertainty():
    w = ws(T=900)
    avgs = simulate_average_t(w, SIG, nu=4, n_paths=20000, seed=2)
    r = price_contract(w, "greater", 100.3, None, sigma_ewma=SIG, sigma_garch=SIG * 1.1, sigma_realized=SIG * 0.9,
                       tod=1.0, se_rel=0.05, t_samples=avgs)
    assert 0 < r.prob_yes < 1
    assert r.uncertainty >= 0.005
    assert set(r.members) == {"ln_ewma", "ln_garch", "ln_realized", "t_mc"}


def test_settlement_window_excludes_close_tick_and_includes_close_minus_60():
    """Verified convention: avg of whole-second ticks at close-60s ... close-1s."""
    from kqt.marketdata.benchmark import BenchmarkSeries, BenchTick
    close = 1_795_399_200_000
    ser = BenchmarkSeries("BRTI")
    for s in range(-70, 5):
        ser.add(BenchTick("BRTI", close + s * 1000, 100.0 + s, None, None, 0, None))
    total, n = ser.settlement_window_partial(close, close + 10_000)
    assert n == 60
    assert total / n == sum(100.0 + s for s in range(-60, 0)) / 60   # -60..-1, close tick excluded
    # mid-window: at close-30s the ticks -60..-30 are observed (31 ticks)
    _, n_mid = ser.settlement_window_partial(close, close - 30_000)
    assert n_mid == 31


def test_future_times_end_one_second_before_close():
    w = ws(T=600)
    t = w.future_times()
    assert len(t) == 60 and t[0] == 600 - 60 and t[-1] == 600 - 1
    w2 = ws(T=30, obs_sum=100.0 * 30, obs_count=30)
    t2 = w2.future_times()
    assert len(t2) == 30 and t2[-1] == 29


def test_garch_horizon_forecast_mean_reverts_after_a_spike():
    from kqt.marketdata import volatility as V
    rng = np.random.default_rng(0)
    r = rng.standard_t(5, size=1500) * 0.001
    r[-5:] *= 8   # volatility burst in the last minutes
    est = V.estimate(np.arange(len(r)), r, 3, "official")
    assert est.garch_path is not None and len(est.garch_path) == 120
    one_step = est.garch
    h60 = est.garch_for_horizon(3600)
    assert h60 < one_step                      # mean reversion: horizon vol below post-spike 1-step vol
    assert abs(est.garch_for_horizon(30) - one_step) < 1e-12
    assert "garch_path" not in est.to_public()


def test_mc_horizon_shock_thins_tails_with_horizon():
    # long horizon => aggregated shock close to Gaussian => matches the LN closed form even with nu=3.5
    w = ws(T=3000)
    avgs = simulate_average_t(w, SIG, nu=3.5, n_paths=200_000, seed=3)
    for k in (99.0, 101.5):
        p_mc, se = prob_condition_samples(avgs, "greater", k, None)
        assert abs(p_mc - prob_avg_above(w, SIG, k)) < 4 * se + 0.01
