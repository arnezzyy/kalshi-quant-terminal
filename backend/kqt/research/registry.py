"""Experiment + strategy registry and the frozen acceptance criteria (P2 / P8).

* Every evaluated variant is logged (config hash, data-snapshot hash, code hash, metrics) so multiple-testing
  corrections count EVERYTHING that was tried, not just the winners.
* Strategy status ladder: experimental → candidate → validated-historical → validated-forward (or rejected).
  Only a strategy explicitly promoted by the user can become the live paper champion; experimental strategies run
  in shadow mode only.
* Acceptance thresholds live in config/stage2_acceptance.json; the file's sha256 is frozen into the registry
  before any test-fold or lockbox evaluation, and evaluation refuses to run if the file later changes.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path

from sqlalchemy import text

from ..config import PROJECT_ROOT

DDL = (
    """CREATE TABLE IF NOT EXISTS experiments (
      id INTEGER PRIMARY KEY AUTOINCREMENT, ts_ms INTEGER, strategy TEXT, version TEXT, phase TEXT,
      config TEXT, config_hash TEXT, data_hash TEXT, code_hash TEXT, metrics TEXT, notes TEXT)""",
    """CREATE TABLE IF NOT EXISTS strategies (
      name TEXT, version TEXT, status TEXT, champion INTEGER DEFAULT 0, shadow INTEGER DEFAULT 1,
      updated_ts_ms INTEGER, reason TEXT, PRIMARY KEY (name, version))""",
    """CREATE TABLE IF NOT EXISTS frozen_criteria (
      sha256 TEXT PRIMARY KEY, frozen_ts_ms INTEGER, content TEXT)""",
)
STATUSES = ("experimental", "candidate", "validated-historical", "validated-forward", "rejected")
CRITERIA_PATH = PROJECT_ROOT / "config" / "stage2_acceptance.json"


def sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def code_hash(paths=("backend/kqt/research", "backend/kqt/strategies", "backend/kqt/decision")) -> str:
    h = hashlib.sha256()
    for p in paths:
        for f in sorted((PROJECT_ROOT / p).rglob("*.py")):
            h.update(f.read_bytes())
    return h.hexdigest()[:16]


def research_engine():
    """Separate SQLite for research bookkeeping: research must never contend with the live terminal's database
    ('database is locked' found 2026-11-24). Existing rows are copied once from the live DB."""
    from ..storage.db import make_engine
    eng = make_engine(f"sqlite:///{PROJECT_ROOT / 'data' / 'research.db'}")
    return eng


def migrate_from_live(research_eng, live_eng) -> int:
    """One-time copy of experiments/strategies/frozen_criteria rows from the live DB (idempotent)."""
    n = 0
    with live_eng.connect() as src, research_eng.begin() as dst:
        for tbl in ("experiments", "strategies", "frozen_criteria", "backfill_state"):
            try:
                rows = [dict(r) for r in src.execute(text(f"SELECT * FROM {tbl}")).mappings()]
            except Exception:  # noqa: BLE001 — table absent in live DB
                continue
            if not rows:
                continue
            try:
                if dst.execute(text(f"SELECT COUNT(*) FROM {tbl}")).scalar():
                    continue
            except Exception:  # noqa: BLE001 — destination table missing: create it like the source
                ddl = src.execute(text("SELECT sql FROM sqlite_master WHERE name=:t"), {"t": tbl}).scalar()
                dst.exec_driver_sql(ddl)
            cols = list(rows[0])
            dst.execute(text(f"INSERT OR IGNORE INTO {tbl} ({','.join(cols)}) VALUES ({','.join(':' + c for c in cols)})"), rows)
            n += len(rows)
    return n


class Registry:
    def __init__(self, engine):
        self.engine = engine
        with engine.begin() as c:
            for d in DDL:
                c.exec_driver_sql(d)

    def log_experiment(self, strategy: str, version: str, phase: str, config: dict, data_hash: str,
                       metrics: dict, notes: str = "") -> int:
        with self.engine.begin() as c:
            r = c.execute(text("INSERT INTO experiments (ts_ms,strategy,version,phase,config,config_hash,data_hash,"
                               "code_hash,metrics,notes) VALUES (:t,:s,:v,:p,:c,:ch,:dh,:code,:m,:n)"),
                          {"t": int(time.time() * 1000), "s": strategy, "v": version, "p": phase,
                           "c": json.dumps(config, default=str), "ch": sha(config), "dh": data_hash,
                           "code": code_hash(), "m": json.dumps(metrics, default=str), "n": notes})
            return int(r.lastrowid)

    def experiments(self, phase: str | None = None) -> list[dict]:
        q = "SELECT * FROM experiments" + (" WHERE phase=:p" if phase else "") + " ORDER BY id"
        with self.engine.connect() as c:
            rows = [dict(r) for r in c.execute(text(q), {"p": phase}).mappings()]
        for r in rows:
            r["metrics"] = json.loads(r["metrics"] or "{}")
            r["config"] = json.loads(r["config"] or "{}")
        return rows

    def n_variants_tried(self, strategy_prefix: str = "") -> int:
        with self.engine.connect() as c:
            return int(c.execute(text("SELECT COUNT(DISTINCT config_hash) FROM experiments WHERE strategy LIKE :p"),
                                 {"p": f"{strategy_prefix}%"}).scalar())

    def set_status(self, name: str, version: str, status: str, reason: str, user_promotion: bool = False) -> None:
        if status not in STATUSES:
            raise ValueError(status)
        if status == "validated-forward" and not user_promotion:
            raise PermissionError("validated-forward requires explicit user promotion")
        with self.engine.begin() as c:
            c.execute(text("INSERT OR REPLACE INTO strategies (name,version,status,champion,shadow,updated_ts_ms,reason) "
                           "VALUES (:n,:v,:s, COALESCE((SELECT champion FROM strategies WHERE name=:n AND version=:v),0),"
                           " 1, :t, :r)"), {"n": name, "v": version, "s": status, "t": int(time.time() * 1000), "r": reason})

    def strategies(self) -> list[dict]:
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(text("SELECT * FROM strategies ORDER BY updated_ts_ms DESC")).mappings()]

    # ---------------------------------------------------------------- frozen acceptance criteria
    def freeze_criteria(self, path: Path = CRITERIA_PATH) -> str:
        content = json.loads(Path(path).read_text())
        h = sha(content)
        with self.engine.begin() as c:
            c.execute(text("INSERT OR IGNORE INTO frozen_criteria VALUES (:h,:t,:c)"),
                      {"h": h, "t": int(time.time() * 1000), "c": json.dumps(content)})
        return h

    def freeze_criteria_version(self, path: Path, approved_by: str) -> str:
        """Additional criteria files (e.g. an additive v2) are versioned separately from v1 and need an explicit
        approval reference. The first freeze of a file is binding and can never be replaced."""
        if not approved_by or not approved_by.strip():
            raise PermissionError(f"freezing {Path(path).name} requires explicit user approval")
        content = json.loads(Path(path).read_text())
        h = sha(content)
        with self.engine.begin() as c:
            c.execute(text("""CREATE TABLE IF NOT EXISTS criteria_versions (
                path TEXT PRIMARY KEY, sha256 TEXT, frozen_ts_ms INTEGER, approved_by TEXT, content TEXT)"""))
            c.execute(text("INSERT OR IGNORE INTO criteria_versions VALUES (:p,:h,:t,:a,:c)"),
                      {"p": Path(path).name, "h": h, "t": int(time.time() * 1000), "a": approved_by,
                       "c": json.dumps(content)})
            first = c.execute(text("SELECT sha256 FROM criteria_versions WHERE path=:p"), {"p": Path(path).name}).scalar()
        if first != h:
            raise RuntimeError(f"{Path(path).name} was already frozen with different content — refused")
        return h

    def criteria_version(self, path: Path) -> dict:
        """Load a non-v1 criteria file; refuse if not frozen or changed since freezing."""
        content = json.loads(Path(path).read_text())
        with self.engine.connect() as c:
            try:
                first = c.execute(text("SELECT sha256 FROM criteria_versions WHERE path=:p"),
                                  {"p": Path(path).name}).scalar()
            except Exception:  # noqa: BLE001 — table absent: nothing frozen yet
                first = None
        if first is None:
            raise RuntimeError(f"{Path(path).name} is not frozen (requires user approval)")
        if sha(content) != first:
            raise RuntimeError(f"{Path(path).name} changed after freezing — evaluation refused")
        return content

    def criteria(self, path: Path = CRITERIA_PATH) -> dict:
        """Load criteria; refuse if the file differs from the first frozen version."""
        content = json.loads(Path(path).read_text())
        with self.engine.connect() as c:
            first = c.execute(text("SELECT sha256 FROM frozen_criteria ORDER BY frozen_ts_ms LIMIT 1")).first()
        if first is None:
            raise RuntimeError("acceptance criteria not frozen yet: call freeze_criteria() before evaluation")
        if sha(content) != first[0]:
            raise RuntimeError("acceptance criteria file changed after freezing — evaluation refused")
        return content


def _num(d, key: str) -> float | None:
    """Numeric evidence field, or None when it is missing, None (e.g. a bootstrap CI that could not be computed),
    NaN, or not numeric. ±inf is kept (a profit factor with no losing events is a real value)."""
    v = d.get(key) if isinstance(d, dict) else None
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def evaluate_acceptance(res: dict, crit: dict) -> dict:
    """Map a strategy's out-of-sample results onto the frozen criteria. Each item: PASS / FAIL / INSUFFICIENT-DATA.
    A criterion whose required evidence is missing / None / NaN is INSUFFICIENT-DATA — never PASS, never a crash."""
    out = {}
    B = crit["strategy"]

    def put(name, detail, need: dict, test, insufficient=False):
        missing = sorted(k for k, v in need.items() if v is None)
        if insufficient or missing:
            r = "INSUFFICIENT-DATA"
        else:
            r = "PASS" if test(**need) else "FAIL"
        d = {"result": r, "detail": detail}
        if missing:
            d["missing"] = missing
        out[name] = d

    days, n_ev = _num(res, "oos_days") or 0, _num(res, "traded_event_hours") or 0
    insuff = days < B["min_oos_days"] or n_ev < B["min_traded_event_hours"]
    out["B1_sample_size"] = {"result": "INSUFFICIENT-DATA" if insuff else "PASS",
                             "detail": f"{int(days)} OOS days, {int(n_ev)} traded event-hours"}
    sec = lambda k: res.get(k) or {}                                            # noqa: E731
    ll, llt, c = sec("logloss_improvement_ci"), sec("logloss_improvement_traded_ci"), sec("stacking_c_ci")
    put("B2_beats_market_all", ll, {"lo": _num(ll, "lo")}, lambda lo: lo > 0, insuff)
    put("B2_beats_market_traded", llt, {"lo": _num(llt, "lo")}, lambda lo: lo > 0, insuff)
    put("B3_incremental_information", c, {"lo": _num(c, "lo")}, lambda lo: lo > 0, insuff)
    cal = sec("calibration_traded")
    put("B4_calibration_traded", cal,
        {"slope_lo": _num(cal, "slope_lo"), "slope_hi": _num(cal, "slope_hi"), "ece": _num(cal, "ece")},
        lambda slope_lo, slope_hi, ece: slope_lo <= 1 <= slope_hi and ece <= B["max_ece"], insuff)
    e = sec("realized_edge")
    put("B5_realized_edge", e, {"lo": _num(e, "lo"), "point": _num(e, "point"), "predicted": _num(e, "predicted")},
        lambda lo, point, predicted: lo > 0 and point >= B["min_realized_edge_fraction"] * predicted, insuff)
    p = sec("pnl")
    put("B6_net_economics", p,
        {k: _num(p, k) for k in ("lo", "profit_factor", "positive_fold_share", "ex_top1pct", "max_drawdown_frac")},
        lambda lo, profit_factor, positive_fold_share, ex_top1pct, max_drawdown_frac:
            lo > 0 and profit_factor >= B["min_profit_factor"] and positive_fold_share >= B["min_positive_fold_share"]
            and ex_top1pct > 0 and max_drawdown_frac <= B["max_drawdown_frac"], insuff)
    put("B7_multiple_testing", {"spa_p": res.get("spa_p")}, {"spa_p": _num(res, "spa_p")},
        lambda spa_p: spa_p < B["spa_alpha"], insuff)
    x = sec("execution")
    put("B8_execution_realism", x, {}, lambda: bool(x.get("tier_d_consistent"))
        and not x.get("markout_significantly_negative", True), insufficient=x.get("tier_d_insufficient", True))
    cc = sec("concentration")
    put("B9_concentration", cc, {"max_event_share": _num(cc, "max_event_share"), "cvar_ok": cc.get("cvar_ok")},
        lambda max_event_share, cvar_ok: max_event_share <= B["max_single_event_share"] and bool(cvar_ok), insuff)
    verdict = ("validated-historical" if all(v["result"] == "PASS" for v in out.values())
               else "insufficient-data" if any(v["result"] == "INSUFFICIENT-DATA" for v in out.values())
               else "rejected")
    return {"criteria": out, "verdict": verdict}
