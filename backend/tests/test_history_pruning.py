from collections import defaultdict, deque

from kqt.service import prune_ticker_histories


def test_prune_drops_untracked_tickers_only():
    """Regression: per-ticker histories of expired hourly markets were never removed, so memory and full-GC time
    grew with uptime until the event loop (and API) stalled."""
    ph = defaultdict(lambda: deque(maxlen=4000))
    th = defaultdict(lambda: deque(maxlen=1000))
    fd, ft = {}, {}
    for t in ("OLD-1", "OLD-2", "LIVE-1"):
        ph[t].append((1, 0.1, 0.2, 0.15))
        th[t].append((1, 0.1, 1, "yes"))
        fd[t] = deque([1.0], maxlen=5000)
    ft["OLD-1"] = deque([(1, 0.1, 1, "yes")], maxlen=2000)
    n = prune_ticker_histories({"LIVE-1", "HELD-9"}, ph, th, fd, ft)
    assert n == 2 + 2 + 2 + 1
    assert set(ph) == set(th) == set(fd) == {"LIVE-1"} and ft == {}
    assert prune_ticker_histories({"LIVE-1"}, ph, th, fd, ft) == 0          # idempotent


def test_prune_expired_mc_drops_past_close_times_only():
    import numpy as np
    from kqt.service import prune_expired_mc
    now = 10_000.0
    cache = {("BTC", now - 3600): (0, np.zeros(3)), ("BTC", now + 1800): (0, np.zeros(3)),
             ("ETH", now - 30): (0, np.zeros(3))}            # closed 30 s ago: kept (grace for settlement)
    assert prune_expired_mc(cache, now) == 1
    assert set(cache) == {("BTC", now + 1800), ("ETH", now - 30)}


def test_price_history_is_change_only_with_heartbeat():
    from collections import deque
    from kqt.service import hist_append
    dq = deque(maxlen=3000)
    assert hist_append(dq, (0, 0.40, 0.42, 0.41001, 0.10))
    assert not hist_append(dq, (1, 0.40, 0.42, 0.41004, 0.104))     # unchanged at display precision
    assert hist_append(dq, (2, 0.41, 0.42, 0.41, 0.10))             # bid moved
    assert not hist_append(dq, (20, 0.41, 0.42, 0.41, 0.10))
    assert hist_append(dq, (33, 0.41, 0.42, 0.41, 0.10))            # 30 s heartbeat keeps charts continuous
    for t in range(40, 4000):                                       # a static book for an hour adds ~130 points, not 3,960
        hist_append(dq, (t, 0.41, 0.42, 0.41, 0.10))
    assert len(dq) < 140


def test_flow_tracker_keeps_only_its_horizon():
    from kqt.strategies.microstructure import FlowTracker
    f = FlowTracker(horizon_s=300)
    for t in range(0, 3600, 2):
        f.on_delta("T", float(t))
        f.on_trade("T", 0.5, 1.0, "yes", float(t))
    assert len(f.deltas["T"]) <= 151 and len(f.trades["T"]) <= 151
    s = f.stats("T", now=3598.0)
    assert s["trades_5m"] == 151 and abs(s["quote_revisions_per_min"] - 30.0) < 0.5
