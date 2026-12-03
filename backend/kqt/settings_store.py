"""Persistent application settings (Phase C / Settings page).

- Non-secret settings: data/settings.json (deep-merged over DEFAULTS; unknown keys ignored).
- Secrets (Telegram bot token / chat id, Discord webhook): data/secrets.json, file mode 0600, written only by the local
  backend. The API NEVER returns secret values — only `configured` flags and a short non-reversible hint.
- `data/` is git-ignored. .env values (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) remain a fallback.

Alert sensitivity presets only FILTER notifications. They cannot loosen decide(), the risk manager or any hard gate.
"""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path

ASSETS = ["BTC", "ETH", "SOL", "XRP", "HYPE"]

PRESETS = {
    # Thresholds applied ON TOP of the decision engine (which must already say TRADE on the analysis decision).
    # "strict" encodes the Stage 2 / 2.5 evidence: no taker longshots (<70¢ lost 1–3¢), spreads ≤ 2¢ (wider spreads
    # lost 2.5–8¢), ≥ 20 min to close (≤ 10 min was the worst bucket), fresh books, and ONLY assets where the model
    # showed information beyond the market price out of sample (XRP, HYPE today: β lower bound > 0).
    "strict": {"min_cons_ev": 0.03, "min_secs_to_close": 1200, "max_spread": 0.02, "min_depth": 20,
               "max_uncertainty": 0.03, "block_cautions": ["longshot", "wide_spread", "late", "stale_book"],
               "watchlist_min_gap": 1.0, "min_confidence": "MEDIUM", "require_asset_evidence": True,
               "max_book_age_s": 10, "block_news": True, "block_volatile": True, "block_contrary_flow": True},
    "conservative": {"min_cons_ev": 0.03, "min_secs_to_close": 900, "max_spread": 0.03, "min_depth": 20,
                     "max_uncertainty": 0.05, "block_cautions": ["longshot", "wide_spread", "late", "stale_book"],
                     "watchlist_min_gap": 0.10, "min_confidence": "LOW", "require_asset_evidence": False,
                     "max_book_age_s": 30, "block_news": True, "block_volatile": False, "block_contrary_flow": False},
    "balanced": {"min_cons_ev": 0.02, "min_secs_to_close": 600, "max_spread": 0.05, "min_depth": 10,
                 "max_uncertainty": 0.08, "block_cautions": ["late", "stale_book"], "watchlist_min_gap": 0.07,
                 "min_confidence": "INSUFFICIENT DATA", "require_asset_evidence": False, "max_book_age_s": 60,
                 "block_news": False, "block_volatile": False, "block_contrary_flow": False},
    "exploratory": {"min_cons_ev": 0.01, "min_secs_to_close": 300, "max_spread": 0.10, "min_depth": 5,
                    "max_uncertainty": 0.15, "block_cautions": ["stale_book"], "watchlist_min_gap": 0.05,
                    "min_confidence": "INSUFFICIENT DATA", "require_asset_evidence": False, "max_book_age_s": 60,
                    "block_news": False, "block_volatile": False, "block_contrary_flow": False},
}
PUSH_CATEGORIES_DEFAULT = {"experimental": True, "improved": False, "invalid": False, "watchlist": False,
                           "fills": False, "rejects": False, "settlements": False, "market_moves": False,
                           "news": False, "feed": False, "stale": False, "risk": False, "storage": False}

CONFIDENCE_ORDER = {"INSUFFICIENT DATA": 0, "UNVERIFIED": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}

DEFAULTS: dict = {
    "notifications": {
        "sensitivity": "strict",
        "channels": {"telegram": True, "browser": False, "discord": False},
        # what may be PUSHED to Telegram/Discord (everything is always recorded in the dashboard alert center)
        "telegram_categories": dict(PUSH_CATEGORIES_DEFAULT),
        "telegram_critical": True,
        "categories": {"experimental": True, "watchlist": False, "improved": True, "invalid": True, "fills": True,
                       "rejects": True, "settlements": True, "market_moves": True, "news": True, "feed": True,
                       "stale": True, "risk": True, "storage": True},
        "cooldown_min": 30, "material_ev_cents": 1.0, "hourly_limit": 3, "group_by_event": True,
        "confirm_s": 20, "invalid_grace_s": 60, "muted_until": 0,
        "market_move_sigma": 3.0,
        "quiet_hours": {"enabled": False, "start": "23:00", "end": "07:00", "allow_critical": True},
    },
    "monitored_assets": list(ASSETS),
    "chart": {"timeframe": "1h", "resolution": "1s",
              "indicators": {"sma": True, "ema": True, "vwap": True, "vol_bands": True, "prob_range": True,
                             "momentum": True, "imbalance": True, "news": True, "signals": True, "paper": True}},
    "display": {"show_one_sided": False, "prob_decimals": 1, "compact_tables": False},
    "dashboard_url": "http://localhost:3100",
    "paper": {"auto_trade": True},   # A-1.1 control auto entries (False = paused; predictions still recorded)
    "paper_risk": {},          # daily_loss_usd: user-set (1…capital); per_position_usd / event_usd: tighten-only
}

SECRET_KEYS = ("telegram_bot_token", "telegram_chat_id", "discord_webhook_url")


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k not in base:
            continue                                     # ignore unknown keys (no arbitrary injection)
        if k == "paper_risk":
            out[k] = dict(v or {})
        elif isinstance(base[k], dict) and isinstance(v, dict) and base[k]:
            out[k] = _merge(base[k], v)
        else:
            out[k] = v
    return out


def _hint(v: str | None) -> str | None:
    return None if not v else ("…" + v[-4:] if len(v) > 8 else "set")


class SettingsStore:
    def __init__(self, data_dir: Path, env_telegram_token: str = "", env_telegram_chat: str = ""):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "settings.json"
        self.secret_path = self.dir / "secrets.json"
        self._lock = threading.Lock()
        self._env = {"telegram_bot_token": env_telegram_token or "", "telegram_chat_id": env_telegram_chat or ""}
        self.data = self._load()
        self._secrets = self._load_secrets()

    # ---------------- non-secret
    def _load(self) -> dict:
        try:
            return _merge(DEFAULTS, json.loads(self.path.read_text()))
        except (OSError, ValueError):
            return copy.deepcopy(DEFAULTS)

    def get(self) -> dict:
        return copy.deepcopy(self.data)

    def update(self, patch: dict) -> dict:
        with self._lock:
            new = _merge(self.data, patch)
            self._validate(new)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(new, indent=1))
            tmp.replace(self.path)
            self.data = new
        return self.get()

    @staticmethod
    def _validate(s: dict) -> None:
        n = s["notifications"]
        if n["sensitivity"] not in PRESETS:
            raise ValueError(f"sensitivity must be one of {list(PRESETS)}")
        if not (0 <= float(n["cooldown_min"]) <= 1440 and 0 <= float(n["material_ev_cents"]) <= 100
                and 1 <= int(n["hourly_limit"]) <= 200 and 0.5 <= float(n["market_move_sigma"]) <= 20
                and 0 <= float(n["confirm_s"]) <= 600 and 0 <= float(n["invalid_grace_s"]) <= 1800
                and float(n["muted_until"]) >= 0):
            raise ValueError("notification limits out of range")
        for k in ("start", "end"):
            hh, mm = str(n["quiet_hours"][k]).split(":")
            if not (0 <= int(hh) < 24 and 0 <= int(mm) < 60):
                raise ValueError("quiet hours must be HH:MM")
        if not isinstance(s["paper"].get("auto_trade"), bool):
            raise ValueError("paper.auto_trade must be true or false")
        if not set(s["monitored_assets"]) <= set(ASSETS) or not s["monitored_assets"]:
            raise ValueError(f"monitored_assets must be a non-empty subset of {ASSETS}")

    def preset(self) -> dict:
        return dict(PRESETS[self.data["notifications"]["sensitivity"]])

    # ---------------- secrets
    def _load_secrets(self) -> dict:
        try:
            return {k: v for k, v in json.loads(self.secret_path.read_text()).items() if k in SECRET_KEYS}
        except (OSError, ValueError):
            return {}

    def secret(self, key: str) -> str:
        return self._secrets.get(key) or self._env.get(key, "")

    def set_secrets(self, **kv: str | None) -> None:
        with self._lock:
            cur = dict(self._secrets)
            for k, v in kv.items():
                if k not in SECRET_KEYS:
                    raise KeyError(k)
                if v is None:
                    continue
                v = str(v).strip()
                if v:
                    cur[k] = v
                else:
                    cur.pop(k, None)                         # empty string clears
            tmp = self.secret_path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(cur, f)
            os.chmod(tmp, 0o600)
            tmp.replace(self.secret_path)
            self._secrets = cur

    def secrets_public(self) -> dict:
        tok, chat, dwh = (self.secret("telegram_bot_token"), self.secret("telegram_chat_id"),
                          self.secret("discord_webhook_url"))
        src = lambda k: "settings" if self._secrets.get(k) else ("env" if self._env.get(k) else None)  # noqa: E731
        return {"telegram": {"configured": bool(tok and chat), "token_set": bool(tok), "chat_id_set": bool(chat),
                             "token_hint": _hint(tok), "chat_id_hint": _hint(chat), "source": src("telegram_bot_token")},
                "discord": {"configured": bool(dwh), "webhook_hint": _hint(dwh)}}
