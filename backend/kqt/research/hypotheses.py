"""Hypothesis pre-registration (Stage 2 extension, X1).

Lifecycle:  draft → frozen (sha256 recorded; requires explicit user approval) → lockbox-confirmed | abandoned
            → forward-shadow → (validated only via the frozen acceptance criteria, never automatically).

Guarantees enforced here:
- A frozen spec can never be edited: a changed spec is a NEW revision (counted for multiple testing), at most
  MAX_REVISIONS per family.
- The historical lockbox can be opened exactly ONCE, only for frozen hypotheses, and only with an explicit
  user-approval token. Every attempt is recorded. Nothing in the application calls open_lockbox().
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from sqlalchemy import text

from ..config import PROJECT_ROOT

SPEC_DIR = PROJECT_ROOT / "config" / "hypotheses"
MAX_REVISIONS = 2
STATUSES = ("draft", "frozen", "lockbox-confirmed", "abandoned", "shelved", "forward-shadow")
DDL = (
    """CREATE TABLE IF NOT EXISTS hypotheses (
      id TEXT, revision INTEGER, family TEXT, title TEXT, status TEXT, sha256 TEXT, spec TEXT,
      created_ts_ms INTEGER, frozen_ts_ms INTEGER, approved_by TEXT, note TEXT, PRIMARY KEY (id, revision))""",
    """CREATE TABLE IF NOT EXISTS lockbox_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT, ts_ms INTEGER, event TEXT, run_id TEXT, hypotheses TEXT, detail TEXT)""",
    # database-level guarantee: at most ONE 'opened' event can ever exist (closes check-then-insert races)
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_lockbox_opened_once ON lockbox_events(event) WHERE event = 'opened'",
)


class LockboxError(RuntimeError):
    pass


def sha(spec: dict) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class HypothesisRegistry:
    def __init__(self, engine):
        self.engine = engine
        with engine.begin() as c:
            for d in DDL:
                c.execute(text(d))

    # ------------------------------------------------------------------ drafts / revisions
    def upsert_draft(self, spec: dict) -> dict:
        """Create or update the latest DRAFT revision. A frozen latest revision is never modified."""
        hid = spec["id"]
        now = int(time.time() * 1000)
        with self.engine.begin() as c:
            row = c.execute(text("SELECT revision, status, sha256 FROM hypotheses WHERE id=:i ORDER BY revision DESC LIMIT 1"),
                            {"i": hid}).first()
            if row is None:
                rev = 1
            elif row[1] == "draft":
                rev = row[0]
                c.execute(text("DELETE FROM hypotheses WHERE id=:i AND revision=:r"), {"i": hid, "r": rev})
            else:
                if row[2] == sha(spec):
                    return self.get(hid)                       # identical to the frozen spec: nothing to do
                rev = row[0] + 1
                if rev > MAX_REVISIONS + 1:
                    raise ValueError(f"{hid}: revision limit reached ({MAX_REVISIONS} revisions after the original)")
            c.execute(text("INSERT INTO hypotheses VALUES (:i,:r,:f,:t,'draft',:h,:s,:ts,NULL,NULL,:n)"),
                      {"i": hid, "r": rev, "f": spec.get("family", hid), "t": spec.get("title", ""), "h": sha(spec),
                       "s": json.dumps(spec, sort_keys=True), "ts": now, "n": spec.get("note", "")})
        return self.get(hid)

    def freeze(self, hid: str, approved_by: str) -> dict:
        """Freeze the latest draft. `approved_by` must record the user's explicit approval (X2 checkpoint)."""
        if not approved_by or not approved_by.strip():
            raise PermissionError("freezing a hypothesis requires an explicit user approval reference")
        with self.engine.begin() as c:
            row = c.execute(text("SELECT revision, status FROM hypotheses WHERE id=:i ORDER BY revision DESC LIMIT 1"),
                            {"i": hid}).first()
            if row is None or row[1] != "draft":
                raise ValueError(f"{hid}: no draft to freeze")
            c.execute(text("UPDATE hypotheses SET status='frozen', frozen_ts_ms=:t, approved_by=:a WHERE id=:i AND revision=:r"),
                      {"t": int(time.time() * 1000), "a": approved_by, "i": hid, "r": row[0]})
        return self.get(hid)

    def set_status(self, hid: str, status: str, note: str = "") -> None:
        if status not in STATUSES or status in ("draft", "frozen"):
            raise ValueError(f"invalid transition to {status}")
        with self.engine.begin() as c:
            row = c.execute(text("SELECT revision, status FROM hypotheses WHERE id=:i ORDER BY revision DESC LIMIT 1"),
                            {"i": hid}).first()
            if row is None or row[1] == "draft":
                raise ValueError(f"{hid}: only frozen hypotheses can change status")
            c.execute(text("UPDATE hypotheses SET status=:s, note=:n WHERE id=:i AND revision=:r"),
                      {"s": status, "n": note, "i": hid, "r": row[0]})

    # ------------------------------------------------------------------ lockbox (single use)
    def lockbox_state(self) -> dict:
        with self.engine.connect() as c:
            ev = [dict(r._mapping) for r in c.execute(text("SELECT * FROM lockbox_events ORDER BY id"))]
        opened = [e for e in ev if e["event"] == "opened"]
        return {"sealed": not opened, "opened": opened[0] if opened else None, "events": ev}

    def _log(self, event: str, run_id: str, hids: list[str], detail: str) -> None:
        with self.engine.begin() as c:                      # own transaction: refusals are recorded even on error
            c.execute(text("INSERT INTO lockbox_events (ts_ms, event, run_id, hypotheses, detail) VALUES (:t,:e,:r,:h,:d)"),
                      {"t": int(time.time() * 1000), "e": event, "r": run_id, "h": json.dumps(hids), "d": detail})

    def open_lockbox(self, run_id: str, hids: list[str], approval: str) -> dict:
        def refuse(msg: str):
            self._log("refused", run_id, hids, msg)
            raise LockboxError(msg)
        with self.engine.connect() as c:
            already = c.execute(text("SELECT COUNT(*) FROM lockbox_events WHERE event='opened'")).scalar()
            rows = {h: c.execute(text("SELECT status, sha256, revision FROM hypotheses WHERE id=:i "
                                      "ORDER BY revision DESC LIMIT 1"), {"i": h}).first() for h in hids}
        if already:
            refuse("the lockbox has already been opened; it can never be evaluated again")
        if not approval or not approval.strip():
            refuse("opening the lockbox requires explicit user approval")
        if not hids:
            refuse("no hypotheses given")
        for h, r in rows.items():
            if r is None or r[0] != "frozen":
                refuse(f"{h} is not frozen — only pre-registered, frozen hypotheses may be evaluated")
        shas = {h: {"sha256": r[1], "revision": r[2]} for h, r in rows.items()}
        try:
            self._log("opened", run_id, hids, json.dumps({"approval": approval, "specs": shas}))
        except Exception as e:  # noqa: BLE001 — unique index: a concurrent opener won
            refuse(f"the lockbox has already been opened ({type(e).__name__})")
        return {"opened": True, "run_id": run_id, "specs": shas}

    # ------------------------------------------------------------------ queries
    def get(self, hid: str) -> dict | None:
        rows = self.all(hid)
        return rows[0] if rows else None

    def all(self, hid: str | None = None) -> list[dict]:
        q = "SELECT * FROM hypotheses" + (" WHERE id=:i" if hid else "") + " ORDER BY id, revision DESC"
        with self.engine.connect() as c:
            out = [dict(r._mapping) for r in c.execute(text(q), {"i": hid} if hid else {})]
        for r in out:
            r["spec"] = json.loads(r["spec"])
        return out

    def latest(self) -> list[dict]:
        seen, out = set(), []
        for r in self.all():
            if r["id"] not in seen:
                seen.add(r["id"])
                out.append(r)
        return out

    def n_variants(self) -> int:
        with self.engine.connect() as c:
            return int(c.execute(text("SELECT COUNT(*) FROM hypotheses WHERE status != 'draft'")).scalar() or 0)


def load_spec_files(path: Path = SPEC_DIR) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(Path(path).glob("H*.json"))]
