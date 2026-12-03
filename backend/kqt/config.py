"""Central configuration. All secrets stay server-side; nothing here is ever sent to the frontend
except via `public_view()`, which strips credentials."""
from __future__ import annotations

from decimal import Decimal
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Mode(str, Enum):
    PAPER = "paper"
    DEMO = "demo"
    LIVE = "live"


class KalshiEnv(str, Enum):
    PROD = "prod"
    DEMO = "demo"


class KalshiEndpoints(BaseModel):
    env: KalshiEnv
    rest_base: str
    ws_url: str


# Verified against docs.kalshi.com (api_environments) on 2026-11-22.
ENDPOINTS: dict[KalshiEnv, KalshiEndpoints] = {
    KalshiEnv.PROD: KalshiEndpoints(
        env=KalshiEnv.PROD,
        rest_base="https://api.elections.kalshi.com/trade-api/v2",
        ws_url="wss://api.elections.kalshi.com/trade-api/ws/v2",
    ),
    KalshiEnv.DEMO: KalshiEndpoints(
        env=KalshiEnv.DEMO,
        rest_base="https://demo-api.kalshi.co/trade-api/v2",
        ws_url="wss://demo-api.kalshi.co/trade-api/ws/v2",
    ),
}


class Asset(str, Enum):
    BTC = "BTC"
    ETH = "ETH"
    SOL = "SOL"
    XRP = "XRP"
    HYPE = "HYPE"


# CF Benchmarks index IDs (docs: websockets/cfbenchmarks-value).
BENCHMARK_INDEX: dict[Asset, str] = {
    Asset.BTC: "BRTI",
    Asset.ETH: "ETHUSD_RTI",
    Asset.SOL: "SOLUSD_RTI",
    Asset.XRP: "XRPUSD_RTI",
    Asset.HYPE: "HYPEUSD_RTI",
}

# Words that must appear in rules_primary to confirm the benchmark for each asset.
BENCHMARK_RULE_MARKERS: dict[Asset, tuple[str, ...]] = {
    Asset.BTC: ("BRTI", "Bitcoin Real-Time Index"),
    Asset.ETH: ("ETHUSD_RTI", "ERTI", "Ethereum Real-Time Index"),
    Asset.SOL: ("SOLUSD_RTI",),
    Asset.XRP: ("XRPUSD_RTI",),
    Asset.HYPE: ("HYPEUSD_RTI",),
}

# Hourly series discovered from GET /series?category=Crypto (frequency=hourly) on 2026-11-22.
# Each market's rules are still verified individually at discovery time.
HOURLY_SERIES: dict[Asset, tuple[str, ...]] = {
    Asset.BTC: ("KXBTCD", "KXBTC"),
    Asset.ETH: ("KXETHD", "KXETH"),
    Asset.SOL: ("KXSOLD", "KXSOLE", "KXSOL"),
    Asset.XRP: ("KXXRPD", "KXXRP", "KXRIPPLE"),
    Asset.HYPE: ("KXHYPED", "KXHYPE"),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    kqt_mode: Mode = Mode.PAPER
    kqt_market_data_env: KalshiEnv = KalshiEnv.PROD

    kalshi_prod_key_id: str = ""
    kalshi_prod_private_key_path: str = "keys/kalshi-prod.pem"
    kalshi_demo_key_id: str = ""
    kalshi_demo_private_key_path: str = "keys/kalshi-demo.pem"

    kqt_database_url: str = f"sqlite:///{PROJECT_ROOT / 'data' / 'kqt.db'}"

    kqt_paper_capital: Decimal = Decimal("10000")
    kqt_risk_per_position_pct: Decimal = Decimal("0.0025")
    kqt_risk_per_position_usd: Decimal = Decimal("25")
    kqt_risk_event_pct: Decimal = Decimal("0.02")
    kqt_risk_event_usd: Decimal = Decimal("200")
    kqt_risk_daily_loss_pct: Decimal = Decimal("0.02")
    kqt_risk_daily_loss_usd: Decimal = Decimal("200")
    kqt_risk_correlated_crypto_pct: Decimal = Decimal("0.04")
    kqt_min_depth_contracts: Decimal = Decimal("5")
    kqt_max_spread: Decimal = Decimal("0.10")
    kqt_max_benchmark_staleness_s: float = 5.0
    kqt_max_book_staleness_s: float = 30.0
    kqt_no_open_within_s: int = 90
    kqt_min_net_edge: Decimal = Decimal("0.02")
    kqt_uncertainty_k: float = 1.0

    kqt_fee_taker_coef: Decimal = Decimal("0.07")
    kqt_fee_maker_coef: Decimal = Decimal("0.0175")
    kqt_balance_precision: Decimal = Decimal("0.01")

    kqt_paper_latency_ms: int = 500
    kqt_paper_auto_trade: bool = True

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    kqt_llm_news_enabled: bool = False
    anthropic_api_key: str = ""

    # ---- storage policy ----
    kqt_focus_per_event: int = 8                 # full-depth recording: K near-the-money markets per event
    kqt_archive_delta_net_ms: int = 1000         # archive-side delta netting window (0 = raw); live books exact
    kqt_archive_target_gb: float = 5.0           # soft target for local market-data archives
    kqt_archive_hard_gb: float = 6.0             # hard budget: nonessential collection pauses above this
    kqt_min_free_gb: float = 15.0                # never let free disk fall below this
    kqt_free_warn_margin_gb: float = 3.0         # warn when free < min_free + margin
    kqt_detail_retention_hours: int = 72         # detailed order-book history kept locally (48–72 h)
    kqt_retention_auto_delete_detail: bool = False   # if True (your opt-in), detail older than retention is
                                                     # deleted automatically AFTER its compact summary is verified

    kqt_rest_read_rps: float = 8.0   # Basic tier: 200 tokens/s, 10 tokens per read => 20 rps; leave headroom for research

    @property
    def database_url(self) -> str:
        """Relative sqlite paths resolve against the project root, not the process working directory."""
        u = self.kqt_database_url
        if u.startswith("sqlite:///") and not u.startswith("sqlite:////"):
            return f"sqlite:///{PROJECT_ROOT / u.removeprefix('sqlite:///')}"
        return u

    def key_for(self, env: KalshiEnv) -> tuple[str, Path | None]:
        if env is KalshiEnv.PROD:
            kid, path = self.kalshi_prod_key_id, self.kalshi_prod_private_key_path
        else:
            kid, path = self.kalshi_demo_key_id, self.kalshi_demo_private_key_path
        p = Path(path)
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        return kid.strip(), (p if p.exists() else None)

    def has_credentials(self, env: KalshiEnv) -> bool:
        kid, path = self.key_for(env)
        return bool(kid) and path is not None

    @property
    def live_trading_enabled(self) -> bool:
        # STAGE 1 HARD GATE: live trading cannot be enabled by configuration.
        return False

    def public_view(self) -> dict:
        return {
            "mode": self.kqt_mode.value,
            "market_data_env": self.kqt_market_data_env.value,
            "live_trading_enabled": self.live_trading_enabled,
            "prod_credentials": self.has_credentials(KalshiEnv.PROD),
            "demo_credentials": self.has_credentials(KalshiEnv.DEMO),
            "paper_capital": str(self.kqt_paper_capital),
            "risk": {
                "per_position_pct": str(self.kqt_risk_per_position_pct),
                "per_position_usd": str(self.kqt_risk_per_position_usd),
                "event_pct": str(self.kqt_risk_event_pct),
                "daily_loss_pct": str(self.kqt_risk_daily_loss_pct),
                "correlated_crypto_pct": str(self.kqt_risk_correlated_crypto_pct),
                "min_depth": str(self.kqt_min_depth_contracts),
                "max_spread": str(self.kqt_max_spread),
                "max_benchmark_staleness_s": self.kqt_max_benchmark_staleness_s,
                "no_open_within_s": self.kqt_no_open_within_s,
                "min_net_edge": str(self.kqt_min_net_edge),
            },
            "fees": {"taker_coef": str(self.kqt_fee_taker_coef), "maker_coef": str(self.kqt_fee_maker_coef),
                     "balance_precision": str(self.kqt_balance_precision), "verified": True,
                     "source": "Kalshi Fee Schedule 7.7.26 (kalshi.com/docs/kalshi-fee-schedule.pdf)"},
            "telegram_configured": bool(self.telegram_bot_token and self.telegram_chat_id),
        }


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def set_settings(s: Settings) -> None:
    global _settings
    _settings = s
