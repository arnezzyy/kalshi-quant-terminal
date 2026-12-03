import time

from kqt.config import Asset
from kqt.news.pipeline import NewsItem, NewsStore, canonical_url, classify, parse_feed, simhash64, verify_time
from kqt.notify.notifier import Notification, Notifier

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Bitcoin exchange hacked, withdrawals halted</title><link>https://ex.com/a?utm=1</link>
<pubDate>%s</pubDate></item>
<item><title>Fed holds interest rates steady, Powell signals patience</title><link>https://ex.com/b</link>
<pubDate>%s</pubDate></item>
<item><title>No date item about Solana</title><link>https://ex.com/c</link></item>
</channel></rss>"""


def _rfc(ts):
    return time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(ts)).encode()


def test_parse_classify_and_time_verification():
    now = time.time()
    items = parse_feed("X", RSS % (_rfc(now - 300), _rfc(now - 600)), int(now * 1000))
    by = {i.title[:7]: i for i in items}
    hack = by["Bitcoin"]
    assert hack.category == "exchange_incident" and "BTC" in hack.assets and hack.significance >= 0.8
    assert hack.time_verified
    fed = by["Fed hol"]
    assert fed.category == "macro_rates" and set(fed.assets) == {a.value for a in Asset}
    nodate = by["No date"]
    assert not nodate.time_verified


def test_future_and_ancient_timestamps_unverified():
    now = int(time.time() * 1000)
    assert not verify_time(now + 3600_000, now)
    assert not verify_time(now - 30 * 86_400_000, now)
    assert verify_time(now - 60_000, now)


def test_dedupe_exact_and_near_duplicate():
    s = NewsStore()
    now = int(time.time() * 1000)
    a = NewsItem("1", "A", "Bitcoin ETF sees record inflows on Monday", "u1", now, now, ["BTC"], "general", 0.2, True,
                 simhash=format(simhash64("Bitcoin ETF sees record inflows on Monday"), "016x"))
    b = NewsItem("1", "B", "x", "u1", now, now, [], "general", 0.2, True)
    c = NewsItem("2", "C", "Bitcoin ETF sees record inflows on Monday!", "u2", now, now, ["BTC"], "general", 0.2, True,
                 simhash=format(simhash64("Bitcoin ETF sees record inflows on Monday!"), "016x"))
    assert s.add(a)
    assert not s.add(b)   # same id
    assert not s.add(c)   # near-identical title
    assert s.duplicates_dropped == 2


def test_canonical_url_strips_query():
    assert canonical_url("HTTPS://Ex.com/a/?utm=1") == "https://ex.com/a"


def test_news_risk_filter():
    s = NewsStore()
    now = int(time.time() * 1000)
    s.add(NewsItem("h", "S", "Exchange hacked", "u", now - 120_000, now, ["BTC"], "exchange_incident", 0.85, True))
    r = s.risk_for(Asset.BTC, now)
    assert r["block"] and r["elevated"]
    assert not s.risk_for(Asset.ETH, now)["elevated"]
    # scheduled macro event inside window blocks every asset
    r2 = s.risk_for(Asset.ETH, now, upcoming=[{"title": "CPI", "ts_ms": now + 5 * 60_000}])
    assert r2["block"] and "CPI" in r2["reason"]


async def test_notifier_dedupe_and_expiry():
    n = Notifier()
    assert await n.send(Notification("opportunity", "t", "b", "k1"))
    assert not await n.send(Notification("opportunity", "t", "b", "k1"))       # duplicate
    assert not await n.send(Notification("opportunity", "t", "b", "k2", expires_ms=1))   # expired
    assert len(n.recent) == 1
    assert not n.telegram_enabled
