# Storage policy and safeguards

## Review of the previous implementation (what was wrong)
| Problem | Effect | Correction |
|---|---|---|
| Every order-book delta of all 2,326 markets written to SQLite | ~1.5 GB/hour (~36 GB/day) | Selective recording plus 1-second netting (below) |
| No rotation, retention, or disk monitoring | Unbounded growth; ~26 GB free at the time | Rotation → Parquet, budget guard, retention manager |
| SQLite `auto_vacuum=NONE` | Deleted rows never return disk space to macOS | One-time migration to `INCREMENTAL` (`scripts/storage_vacuum_migrate.py`) |
| Full decision JSON for every NO_TRADE re-evaluation | ~0.6 GB/day | Full JSON only for TRADE; non-focus state changes go to compact summaries |
| Integer ids without AUTOINCREMENT | ids are reused once a table empties, a rotation-safety hazard | Rotation deletes by multi-column row identity; new DBs use AUTOINCREMENT |

## Limits (enforced in code: `kqt/storage/guard.py`; configurable in `.env`)
| Setting | Default | Enforcement |
|---|---|---|
| `KQT_ARCHIVE_TARGET_GB` | 5 | WARN; backfills refused if they would exceed it |
| `KQT_ARCHIVE_HARD_GB` | 6 | PAUSED_BUDGET: full-depth books, reference ticks, features, strategy outputs and news stop being archived |
| `KQT_MIN_FREE_GB` | 15 | PAUSED_DISK: all nonessential archiving stops |
| `KQT_FREE_WARN_MARGIN_GB` | 3 | WARN below 18 GB free, or when growth projects a breach within 24 h; backfills stop |
| Hysteresis | — | Resume only at ≥ floor + margin/2 free **and** ≤ 95% of the hard budget |

- **Never paused:** paper orders, fills and positions; settlements; TRADE decisions; markets; official benchmark
  ticks; notifications; audit log.
- **Live operation is unaffected by any pause.** Live books, signals, paper trading and the dashboard always use
  the full real-time feed.
- **Dropped rows are logged.** Every observation not written while a table is paused is counted per table in
  `storage_drops`, with the reason in force at that moment. It is shown on the Storage page.
- **Manual pauses** (`POST /api/storage/pause`) persist across restarts in `storage_controls`.

## Selective recording
- **Focus set**, recomputed every 60 s:
  - per event, the `KQT_FOCUS_PER_EVENT` (8) two-sided markets nearest the money (mid in [0.03, 0.97])
  - plus every market with an open paper position
  - Entering the focus set writes an anchor snapshot; leaving it writes a `focus_exit` marker, so replay never
    reconstructs an unrecorded period.
- **Netting.** Archived deltas are netted per (market, side, price) over `KQT_ARCHIVE_DELTA_NET_MS` (1,000 ms).
  The archived book is exact at every second boundary. Measured reduction: 4.9×.
- **All other two-sided markets:** `market_summaries` holds the top of book, sizes, depth totals, last price,
  volume and model probability. Rows are written on change, at most once per minute, with a 5-minute heartbeat.

## Rotation (SQLite → Parquet ZSTD, `kqt/storage/rotation.py`)
- **What rotates:** completed UTC hours older than the hot window. Deltas stay hot 1 h, snapshots 2 h, other
  tables 6 h. They are written to `data/parquet/<table>/date=…/hour=HH.pNN.parquet`.
- **Exactly once:**
  1. Stream to a temp file.
  2. Verify the row count and an order-independent key checksum; for book deltas, also a SQLite-vs-Parquet
     replay comparison.
  3. fsync, atomic rename, then record a manifest row (rows, bytes, sha256, key checksum).
  4. Delete from SQLite only the keys read back from the verified file.
- **Recovery** handles every interruption point (tested).
- **Readers** (`kqt/storage/store.py`) treat Parquet as authoritative for rotated hours, so no duplicates appear
  even mid-rotation.
- **Isolation:** rotation runs as a separate, low-priority process under a file lock.
- **Space release:** freed SQLite pages go back to the OS through `PRAGMA incremental_vacuum` once the database
  is in INCREMENTAL mode.

## Retention (no silent deletion)
- Detailed order-book Parquet older than `KQT_DETAIL_RETENTION_HOURS` (72) becomes a *candidate* only if a
  compact summary covers the same hour.
- Candidates are grouped into a **retention plan**. Deleting a plan requires either your approval on the Storage
  page (`POST /api/storage/retention/approve` with `confirm=true`), or your explicit standing opt-in
  `KQT_RETENTION_AUTO_DELETE_DETAIL=true`.
- Every deletion is audit-logged. Nothing else is ever deleted automatically.

## Backfills
Every historical download must use `GuardedJob`:
- it estimates data and temporary bytes first (`estimate_backfill`), and refuses to start if the result would
  exceed the target or leave less than floor + margin free
- it re-checks the guard before **every** batch, and stops the moment storage leaves OK

## Collection-level ladder (automatic enforcement, persisted)
| Level | Recorded | Entered automatically when |
|---|---|---|
| L0 FULL | 8 focus markets/event, depth netted 1 s | never automatically — restored only by the user (`POST /api/storage/restore_full`, refused while the policy requires protection) |
| L1 REDUCED | 3 focus markets/event, depth netted 5 s | projected breach of the 6 GB budget or 15 GB floor within 24 h |
| L2 MINIMAL | no depth deltas; focus snapshots every 5 min; summaries, trades | breach projected within 6 h, archive > 5 GB target, or free disk < floor + 3 GB |
| L3 SAFE_DEGRADED | essential records only (TRADE decisions, paper orders/fills/positions, settlements, benchmark, markets, audit) | archive > 6 GB, free disk < 15 GB, or free disk still falling at L2 |

- **Escalation** is immediate. **De-escalation** goes one level per 30 minutes of verified headroom and never
  automatically below L1.
- The level is persisted and applied in the backend constructor, before any worker starts or writes.
- Backfills run only at L0 with no projected breach (`GuardedJob` re-checks before every batch).
- Simulated test values never persist an escalation.

## Verification report (2026-11-23, actual measurements)
| Check | Evidence | Result |
|---|---|---|
| Rotation reduces actual disk use | SQLite 2.66 GB → 0.464 GB, while 13,084,362 rows moved to 0.157 GB Parquet | PASS |
| SQLite releases space to macOS | one-time VACUUM to INCREMENTAL (2.66 → 1.23 GB), then automatic incremental vacuum after the 06:00 rotation (1.23 → 0.66 → 0.46 GB, freelist 0) | PASS |
| Rotation integrity | 8/8 partitions verified (sha256, row count, key checksum, 0 SQLite rows left); 13/13 paper-fill books replayed from Parquet match the pre-rotation audit; interrupted-rotation tests | PASS |
| No lost or duplicated trading records | paper orders, positions, fills and settlements only increase across restarts; 0 duplicate client order ids; 0 non-simulated; settlements 57/57 match Kalshi | PASS |
| 6 GB budget enforced | live simulation at 6.4 GB → L3 SAFE_DEGRADED; unit tests | PASS |
| 15 GB floor enforced | live simulation at 14.9 GB → L3; at 17.5 GB → L2; unit tests | PASS |
| Projection-based enforcement | live: conservative projection → L1 REDUCED automatically before any breach | PASS |
| Backfills pause near limits | GuardedJob stops mid-run and refuses to start (tests); live `backfill_allowed=false` in every non-L0 state | PASS |
| Live monitoring preserved | WebSocket, benchmark, signals and paper orders kept running through every simulated level | PASS |
| Protections persist across restarts | live restart: L1 in force during startup before any write; unit test | PASS |
| All storage counted | SQLite + WAL + Parquet + temp files + legacy `backend/data/kqt.db` | PASS |
| Telegram notification of storage events | not configured | NOT TESTED (dashboard and browser only) |

**Measured growth at L1** (actual intake × actual Parquet size per row, 0.70 h window): **≈182 MB/day
(7.6 MB/h)** of compressed archive. Detailed order-book deltas are 132 MB/day of that. The SQLite hot window is
bounded by hourly rotation.
