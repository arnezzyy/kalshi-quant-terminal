"""Persistent dataset schema (documented in docs/DATA_SCHEMA.md). SQLite (WAL) by default; Postgres-compatible.

Conventions:
- *_ts_ms columns are integer Unix epoch milliseconds (UTC).
- Prices / money are stored as TEXT decimal strings (exact), quantities likewise.
- `simulated` distinguishes paper/simulated execution events from real ones (real: Stage 3 only).
"""
from __future__ import annotations

from sqlalchemy import (JSON, BigInteger, Boolean, Column, Float, Integer, MetaData, String, Table, Text,
                        UniqueConstraint, Index)

SCHEMA_VERSION = 1
metadata = MetaData()
# New databases: never reuse integer ids after deletion (rotation identity safety). Existing databases keep
# their original definition; rotation additionally matches timestamp/ticker columns (see rotation.py).
_AUTOINC = {"sqlite_autoincrement": True}

schema_info = Table("schema_info", metadata,
                    Column("version", Integer, primary_key=True),
                    Column("applied_ts_ms", BigInteger, nullable=False))

markets = Table("markets", metadata,
                Column("ticker", String(80), primary_key=True),
                Column("event_ticker", String(80), index=True),
                Column("series_ticker", String(40), index=True),
                Column("asset", String(8), index=True),
                Column("strike_type", String(24)),
                Column("floor_strike", Text), Column("cap_strike", Text),
                Column("open_time", String(40)), Column("close_time", String(40), index=True),
                Column("rules_primary", Text),
                Column("rule_verified", Boolean), Column("benchmark_index", String(24)),
                Column("status", String(24)), Column("result", String(16)),
                Column("expiration_value", Text),
                Column("first_seen_ts_ms", BigInteger), Column("updated_ts_ms", BigInteger),
                Column("raw", JSON))

book_snapshots = Table("book_snapshots", metadata,
                       Column("id", Integer, primary_key=True, autoincrement=True),
                       Column("ticker", String(80), index=True),
                       Column("source", String(16)),  # ws_snapshot | rest | periodic
                       Column("sid", Integer), Column("seq", BigInteger), Column("clock", BigInteger),
                       Column("yes", JSON), Column("no", JSON),
                       Column("recv_ts_ms", BigInteger, index=True))

book_deltas = Table("book_deltas", metadata,
                    Column("id", Integer, primary_key=True, autoincrement=True),
                    Column("ticker", String(80), index=True),
                    Column("sid", Integer), Column("seq", BigInteger), Column("clock", BigInteger),
                    Column("side", String(4)), Column("price", Text), Column("delta", Text),
                    Column("exch_ts_ms", BigInteger), Column("recv_ts_ms", BigInteger, index=True))

trades = Table("trades", metadata,
               Column("trade_id", String(64), primary_key=True),
               Column("ticker", String(80), index=True),
               Column("yes_price", Text), Column("no_price", Text), Column("count", Text),
               Column("taker_side", String(8)), Column("exch_ts_ms", BigInteger, index=True),
               Column("recv_ts_ms", BigInteger))

benchmark_ticks = Table("benchmark_ticks", metadata,
                        Column("index_id", String(24), primary_key=True),
                        Column("source_ts_ms", BigInteger, primary_key=True),
                        Column("value", Float), Column("avg60", Float), Column("avg60_window", Integer),
                        Column("sending_ts_ms", BigInteger), Column("recv_ts_ms", BigInteger))

reference_ticks = Table("reference_ticks", metadata,
                        Column("id", Integer, primary_key=True, autoincrement=True),
                        Column("source", String(24)), Column("asset", String(8), index=True),
                        Column("symbol", String(24)), Column("price", Float),
                        Column("source_ts_ms", BigInteger, index=True), Column("recv_ts_ms", BigInteger))

features = Table("features", metadata,
                 Column("id", Integer, primary_key=True, autoincrement=True),
                 Column("asset", String(8), index=True), Column("ts_ms", BigInteger, index=True),
                 Column("data", JSON))

strategy_outputs = Table("strategy_outputs", metadata,
                         Column("id", Integer, primary_key=True, autoincrement=True),
                         Column("ts_ms", BigInteger, index=True), Column("ticker", String(80), index=True),
                         Column("strategy", String(32)), Column("version", String(16)),
                         Column("prob_yes", Float), Column("uncertainty", Float),
                         Column("validated", Boolean), Column("data", JSON))

decisions = Table("decisions", metadata,
                  Column("id", String(48), primary_key=True),
                  Column("ts_ms", BigInteger, index=True), Column("ticker", String(80), index=True),
                  Column("asset", String(8)), Column("action", String(16)),  # TRADE | NO_TRADE
                  Column("side", String(4)), Column("qty", Text), Column("entry_price", Text),
                  Column("conservative_ev_per_contract", Text), Column("reasons", JSON),
                  Column("data", JSON))

news = Table("news", metadata,
             Column("id", String(64), primary_key=True),
             Column("source", String(64)), Column("title", Text), Column("url", Text),
             Column("published_ts_ms", BigInteger, index=True), Column("fetched_ts_ms", BigInteger),
             Column("assets", JSON), Column("category", String(32)), Column("significance", Float),
             Column("time_verified", Boolean), Column("summary", Text), Column("simhash", String(20)))

settlements = Table("settlements", metadata,
                    Column("ticker", String(80), primary_key=True),
                    Column("result", String(16)), Column("expiration_value", Text),
                    Column("our_avg60_estimate", Float), Column("recorded_ts_ms", BigInteger))

paper_orders = Table("paper_orders", metadata,
                     Column("client_order_id", String(64), primary_key=True),
                     Column("decision_id", String(48), index=True),
                     Column("ticker", String(80), index=True), Column("asset", String(8)),
                     Column("side", String(4)), Column("qty", Text), Column("limit_price", Text),
                     Column("status", String(16)), Column("filled_qty", Text), Column("avg_price", Text),
                     Column("fees", Text), Column("reject_reason", Text),
                     Column("simulated", Boolean, nullable=False, default=True),
                     Column("created_ts_ms", BigInteger, index=True), Column("updated_ts_ms", BigInteger),
                     Column("data", JSON))

paper_fills = Table("paper_fills", metadata,
                    Column("id", Integer, primary_key=True, autoincrement=True),
                    Column("client_order_id", String(64), index=True),
                    Column("ticker", String(80)), Column("side", String(4)),
                    Column("qty", Text), Column("price", Text), Column("fee", Text),
                    Column("simulated", Boolean, nullable=False, default=True),
                    Column("ts_ms", BigInteger, index=True))

paper_positions = Table("paper_positions", metadata,
                        Column("ticker", String(80), primary_key=True), Column("side", String(4), primary_key=True),
                        Column("asset", String(8)), Column("event_ticker", String(80)),
                        Column("qty", Text), Column("cost", Text), Column("fees", Text),
                        Column("status", String(16)), Column("payout", Text), Column("realized_pnl", Text),
                        Column("opened_ts_ms", BigInteger), Column("closed_ts_ms", BigInteger),
                        Column("close_time", String(40)))

notifications = Table("notifications", metadata,
                      Column("id", Integer, primary_key=True, autoincrement=True),
                      Column("dedupe_key", String(160), index=True),
                      Column("kind", String(32)), Column("title", Text), Column("body", Text),
                      Column("channels", JSON), Column("ts_ms", BigInteger, index=True),
                      Column("expires_ts_ms", BigInteger))

alert_history = Table("alert_history", metadata,
                      Column("id", Integer, primary_key=True, autoincrement=True),
                      Column("ts_ms", BigInteger, index=True), Column("kind", String(32), index=True),
                      Column("severity", String(16)), Column("title", Text), Column("body", Text),
                      Column("ticker", String(80), index=True), Column("tier", String(16)),
                      Column("channels", JSON), Column("note", Text), Column("data", JSON))

audit_log = Table("audit_log", metadata,
                  Column("id", Integer, primary_key=True, autoincrement=True),
                  Column("ts_ms", BigInteger, index=True), Column("kind", String(48), index=True),
                  Column("data", JSON))

config_versions = Table("config_versions", metadata,
                        Column("id", Integer, primary_key=True, autoincrement=True),
                        Column("ts_ms", BigInteger), Column("hash", String(64)), Column("data", JSON),
                        UniqueConstraint("hash"))

feed_events = Table("feed_events", metadata,
                    Column("id", Integer, primary_key=True, autoincrement=True),
                    Column("ts_ms", BigInteger, index=True), Column("feed", String(48)),
                    Column("event", String(32)), Column("detail", Text))

Index("ix_book_deltas_ticker_seq", book_deltas.c.ticker, book_deltas.c.seq)

# Compact long-term record for EVERY two-sided market (focus and non-focus): written when the top of book or
# model probability changes, at most once per minute per market, plus a heartbeat every 5 minutes.
market_summaries = Table("market_summaries", metadata,
                         Column("id", Integer, primary_key=True, autoincrement=True),
                         Column("ts_ms", BigInteger, index=True), Column("ticker", String(80), index=True),
                         Column("yes_bid", Text), Column("yes_ask", Text),
                         Column("yes_bid_size", Text), Column("yes_ask_size", Text),
                         Column("depth_yes", Text), Column("depth_no", Text),
                         Column("last_price", Text), Column("volume", Text),
                         Column("model_prob_yes", Float), Column("uncertainty", Float),
                         Column("model_version", String(16)), Column("focus", Boolean))


# Apply AUTOINCREMENT (no id reuse) to the integer-keyed append-only tables of NEW databases.
for _t in (book_snapshots, book_deltas, reference_ticks, strategy_outputs, market_summaries, features, paper_fills,
           notifications, alert_history, audit_log, feed_events, config_versions):
    _t.dialect_kwargs["sqlite_autoincrement"] = True
