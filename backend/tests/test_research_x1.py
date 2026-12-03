"""X1 research infrastructure: hypothesis pre-registration, single-use lockbox, NO-TRADE-by-default gate,
criteria versioning (v1 untouched)."""
import json

import pytest

from kqt.research.hypotheses import HypothesisRegistry, LockboxError, load_spec_files
from kqt.research.registry import CRITERIA_PATH, Registry
from kqt.research.selection_gate import GateConfig, gate
from kqt.storage.db import make_engine


@pytest.fixture
def reg(tmp_path):
    return HypothesisRegistry(make_engine(f"sqlite:///{tmp_path}/r.db"))


def test_drafts_freeze_revisions_and_limits(reg):
    spec = {"id": "HX", "family": "f", "title": "t", "rule": "a"}
    assert reg.upsert_draft(spec)["status"] == "draft"
    reg.upsert_draft({**spec, "rule": "b"})                        # drafts can be edited in place
    assert reg.get("HX")["revision"] == 1 and reg.get("HX")["spec"]["rule"] == "b"
    with pytest.raises(PermissionError):
        reg.freeze("HX", approved_by="")
    f = reg.freeze("HX", approved_by="user approval 2026-11-26 (chat)")
    assert f["status"] == "frozen" and f["sha256"]
    assert reg.upsert_draft({**spec, "rule": "b"})["revision"] == 1   # identical to frozen → no new revision
    r2 = reg.upsert_draft({**spec, "rule": "c"})
    assert r2["revision"] == 2 and r2["status"] == "draft"          # frozen spec untouched, new revision instead
    assert [r["status"] for r in reg.all("HX")] == ["draft", "frozen"]
    reg.freeze("HX", "ok")
    reg.upsert_draft({**spec, "rule": "d"})
    reg.freeze("HX", "ok")
    with pytest.raises(ValueError, match="revision limit"):
        reg.upsert_draft({**spec, "rule": "e"})
    assert reg.n_variants() == 3


def test_lockbox_opens_exactly_once_and_only_for_frozen(reg):
    reg.upsert_draft({"id": "HA", "rule": "x"})
    with pytest.raises(LockboxError, match="not frozen"):
        reg.open_lockbox("run1", ["HA"], approval="user ok")
    reg.freeze("HA", "user ok")
    with pytest.raises(LockboxError, match="approval"):
        reg.open_lockbox("run1", ["HA"], approval="")
    assert reg.lockbox_state()["sealed"]
    out = reg.open_lockbox("run2", ["HA"], approval="user ok")
    assert out["opened"] and not reg.lockbox_state()["sealed"]
    with pytest.raises(LockboxError, match="already been opened"):
        reg.open_lockbox("run3", ["HA"], approval="user ok")
    ev = [e["event"] for e in reg.lockbox_state()["events"]]
    assert ev == ["refused", "refused", "opened", "refused"]      # every attempt is recorded


def test_repo_specs_are_valid_drafts(reg):
    specs = load_spec_files()
    assert {s["id"] for s in specs} >= {"H1", "H2", "H3", "H4", "H5"}
    for s in specs:
        assert reg.upsert_draft(s)["status"] == "draft"
    h2 = next(s for s in specs if s["id"] == "H2")
    assert h2["proposed_beta_lo"]["BTC"] == 0.0 and h2["proposed_beta_lo"]["ETH"] == 0.0
    assert "lockbox once" in h2["data_roles"]["confirm"]


def _cand(**kw):
    c = {"asset": "XRP", "side_price": 0.85, "fee": 0.01, "p_lo": 0.89, "quote_age_s": 5, "benchmark_age_s": 1,
         "spread": 0.01, "depth": 50, "secs_to_close": 1800, "rule_verified": True}
    c.update(kw)
    return c


def test_gate_is_no_trade_by_default():
    cfg = GateConfig(blocked_assets=("BTC", "ETH"))
    assert gate(_cand(), cfg, "lockbox-confirmed").trade
    r = gate(_cand(), cfg, "draft")
    assert not r.trade and r.reasons[0].startswith("STATUS")              # drafts / frozen → shadow only
    checks = {"asset": "BTC", "rule_verified": False, "quote_age_s": 120, "benchmark_age_s": 9, "hype_basis_flag": True,
              "spread": 0.05, "depth": 2, "secs_to_close": 300, "macro_blackout": True, "side_price": 0.40,
              "event_cvar_after": 500}
    for k, v in checks.items():
        r = gate(_cand(**{k: v}), cfg, "lockbox-confirmed")
        assert not r.trade, k
    r = gate(_cand(p_lo=0.86), cfg, "lockbox-confirmed")
    assert not r.trade and r.reasons[0].startswith("EV") and r.cons_edge == pytest.approx(0.0)
    assert not gate(_cand(p_lo=None), cfg, "lockbox-confirmed").trade


def test_criteria_v1_untouched_and_v2_requires_approval(tmp_path):
    reg = Registry(make_engine(f"sqlite:///{tmp_path}/c.db"))
    h1 = reg.freeze_criteria()
    assert reg.criteria()["strategy"] == json.loads(CRITERIA_PATH.read_text())["strategy"]
    v2 = tmp_path / "stage2_acceptance_v2.json"
    v2.write_text(json.dumps({"b2_traded": {"min_lo": 0}, "b9_cvar_cap": 100}))
    with pytest.raises(RuntimeError, match="not frozen"):
        reg.criteria_version(v2)
    with pytest.raises(PermissionError):
        reg.freeze_criteria_version(v2, approved_by="")
    reg.freeze_criteria_version(v2, approved_by="user approval")
    assert reg.criteria_version(v2)["b9_cvar_cap"] == 100
    v2.write_text(json.dumps({"b2_traded": {"min_lo": -1}, "b9_cvar_cap": 1000}))      # loosening attempt
    with pytest.raises(RuntimeError, match="changed after freezing"):
        reg.criteria_version(v2)
    with pytest.raises(RuntimeError, match="already frozen"):
        reg.freeze_criteria_version(v2, approved_by="again")
    assert reg.freeze_criteria() == h1 and reg.criteria()                             # v1 still binding & valid


def test_lockbox_single_open_enforced_by_database(reg):
    from sqlalchemy import text
    reg.upsert_draft({"id": "HB", "rule": "x"})
    reg.freeze("HB", "ok")
    reg.open_lockbox("r1", ["HB"], "ok")
    with pytest.raises(Exception):
        with reg.engine.begin() as c:                       # bypassing the API still cannot add a 2nd opening
            c.execute(text("INSERT INTO lockbox_events (ts_ms, event) VALUES (1, 'opened')"))
