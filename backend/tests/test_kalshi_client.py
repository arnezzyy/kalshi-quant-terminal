import base64
import json

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from kqt.config import ENDPOINTS, Asset, KalshiEnv, Settings
from kqt.kalshi.auth import KalshiSigner
from kqt.kalshi.models import parse_settlement_rule
from kqt.kalshi.rest import KalshiREST, LiveTradingDisabled
from kqt.kalshi.ws import KalshiWS


def _key():
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return k, pem


def test_signature_is_rsa_pss_over_ts_method_path_without_query():
    k, pem = _key()
    s = KalshiSigner("kid", pem)
    h = s.headers("get", "https://demo-api.kalshi.co/trade-api/v2/portfolio/balance?x=1", ts_ms=1703123456789)
    assert h["KALSHI-ACCESS-KEY"] == "kid" and h["KALSHI-ACCESS-TIMESTAMP"] == "1703123456789"
    k.public_key().verify(base64.b64decode(h["KALSHI-ACCESS-SIGNATURE"]),
                          b"1703123456789GET/trade-api/v2/portfolio/balance",
                          padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
                          hashes.SHA256())


def test_environment_isolation():
    assert "demo" in ENDPOINTS[KalshiEnv.DEMO].rest_base and "demo" in ENDPOINTS[KalshiEnv.DEMO].ws_url
    assert "demo" not in ENDPOINTS[KalshiEnv.PROD].rest_base
    s = Settings(_env_file=None, kalshi_prod_key_id="SECRET-PROD-KID", kalshi_demo_key_id="SECRET-DEMO-KID",
                 kalshi_prod_private_key_path="/nonexistent/a.pem", kalshi_demo_private_key_path="/nonexistent/b.pem")
    assert s.key_for(KalshiEnv.PROD)[0] == "SECRET-PROD-KID" and s.key_for(KalshiEnv.DEMO)[0] == "SECRET-DEMO-KID"
    assert not s.has_credentials(KalshiEnv.PROD)   # key file missing => no creds
    pv = json.dumps(s.public_view())
    assert "SECRET" not in pv  # no key ids leak
    assert s.live_trading_enabled is False


def test_live_trading_cannot_be_enabled_by_config():
    s = Settings(_env_file=None, kqt_mode="live")
    assert s.live_trading_enabled is False


async def test_order_writes_hard_disabled():
    rest = KalshiREST(KalshiEnv.DEMO, Settings(_env_file=None))
    with pytest.raises(LiveTradingDisabled):
        await rest.create_order(ticker="X", side="bid", count="1", price="0.5")
    with pytest.raises(LiveTradingDisabled):
        await rest.cancel_order("abc")
    await rest.close()


async def test_rest_pagination_and_429_backoff(monkeypatch):
    calls = {"n": 0}

    def handler(req: httpx.Request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": {"code": "too_many_requests"}})
        cur = req.url.params.get("cursor")
        if not cur:
            return httpx.Response(200, json={"markets": [{"ticker": "A"}], "cursor": "c1"})
        return httpx.Response(200, json={"markets": [{"ticker": "B"}], "cursor": ""})

    import kqt.kalshi.rest as R

    async def fast_sleep(_):
        return None
    monkeypatch.setattr(R.asyncio, "sleep", fast_sleep)
    rest = KalshiREST(KalshiEnv.PROD, Settings(_env_file=None), transport=httpx.MockTransport(handler))
    out = await rest.get_markets(event_ticker="E")
    assert [m["ticker"] for m in out] == ["A", "B"]
    assert calls["n"] == 3
    await rest.close()


def test_rule_parser_verifies_benchmark_and_averaging():
    ok = parse_settlement_rule("If the simple average of the sixty seconds of CF Benchmarks' SOLUSD_RTI before 5 PM "
                               "EST is above $99.9999 ...", Asset.SOL)
    assert ok.verified and ok.benchmark_index == "SOLUSD_RTI" and ok.averaging_seconds == 60
    wrong = parse_settlement_rule("If the simple average of the sixty seconds of CF Benchmarks' Bitcoin Real-Time "
                                  "Index (BRTI) ...", Asset.ETH)
    assert not wrong.verified
    noavg = parse_settlement_rule("CF Benchmarks' XRPUSD_RTI at 5 PM", Asset.XRP)
    assert not noavg.verified


class FakeWS:
    def __init__(self, frames):
        self.frames = list(frames)
        self.sent = []

    async def send(self, m):
        self.sent.append(json.loads(m))

    async def close(self):
        pass

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.frames:
            raise StopAsyncIteration
        return json.dumps(self.frames.pop(0))


async def test_ws_subscribes_and_requests_snapshot_on_gap():
    _, pem = _key()
    received = []
    frames = [
        {"type": "subscribed", "id": 1, "msg": {"channel": "orderbook_delta", "sid": 7}},
        {"type": "orderbook_snapshot", "sid": 7, "seq": 1, "msg": {"market_ticker": "T", "yes_dollars_fp": [], "no_dollars_fp": []}},
        {"type": "orderbook_delta", "sid": 7, "seq": 2, "msg": {"market_ticker": "T", "price_dollars": "0.5", "delta_fp": "1", "side": "yes"}},
        {"type": "orderbook_delta", "sid": 7, "seq": 5, "msg": {"market_ticker": "T", "price_dollars": "0.5", "delta_fp": "1", "side": "yes"}},
    ]
    fake = FakeWS(frames)
    holder = {}

    class Conn:
        def __init__(self, url, **kw):
            holder["headers"] = kw.get("additional_headers")
            holder["url"] = url

        async def __aenter__(self):
            return fake

        async def __aexit__(self, *a):
            return False

    async def handler(f):
        received.append(f)

    ws = KalshiWS(KalshiEnv.DEMO, KalshiSigner("kid", pem), handler, connect=Conn)
    ws.book_tickers = {"T"}
    ws.trade_tickers = {"T"}
    ws.ticker_tickers = {"T"}
    ws.set_indices({"BRTI"})

    import asyncio
    task = asyncio.create_task(ws.run())
    await asyncio.sleep(0.2)
    await ws.stop()
    task.cancel()
    assert holder["url"].startswith("wss://demo-api.kalshi.co")
    assert set(holder["headers"]) == {"KALSHI-ACCESS-KEY", "KALSHI-ACCESS-TIMESTAMP", "KALSHI-ACCESS-SIGNATURE"}
    chans = [m["params"].get("channels") for m in fake.sent if m["cmd"] == "subscribe"]
    assert ["orderbook_delta"] in chans and ["cfbenchmarks_value"] in chans and ["market_lifecycle_v2"] in chans
    snaps = [m for m in fake.sent if m["cmd"] == "update_subscription" and m["params"]["action"] == "get_snapshot"]
    assert snaps and snaps[0]["params"]["sid"] == 7
    assert any(f.get("_gap") for f in received)
    assert ws.seq.gaps == 1


def test_relative_sqlite_path_resolves_to_project_root():
    from kqt.config import PROJECT_ROOT
    s = Settings(_env_file=None, kqt_database_url="sqlite:///data/kqt.db")
    assert s.database_url == f"sqlite:///{PROJECT_ROOT / 'data/kqt.db'}"
    assert Settings(_env_file=None, kqt_database_url="sqlite:////tmp/x.db").database_url == "sqlite:////tmp/x.db"


async def test_rest_client_refuses_every_write_method_even_with_credentials():
    _, pem = _key()
    sent = []
    rest = KalshiREST(KalshiEnv.PROD, Settings(_env_file=None), signer=KalshiSigner("kid", pem),
                      transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(201, json={})))
    for m in ("POST", "PUT", "PATCH", "DELETE"):
        with pytest.raises(LiveTradingDisabled):
            await rest._request(m, "/portfolio/events/orders", json={"ticker": "X"}, auth=True)
    assert sent == []   # nothing ever left the process
    await rest.close()


async def test_token_bucket_below_one_per_second_does_not_deadlock():
    import asyncio
    from kqt.kalshi.rest import TokenBucket
    b = TokenBucket(0.8)
    await asyncio.wait_for(b.acquire(), 0.5)          # first token available immediately
    t0 = asyncio.get_event_loop().time()
    await asyncio.wait_for(b.acquire(), 3.0)          # next one after ~1.25 s, not never
    assert 1.0 < asyncio.get_event_loop().time() - t0 < 2.0
