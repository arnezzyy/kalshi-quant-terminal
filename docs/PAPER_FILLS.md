# Paper-trading fill model (Stage 1)

Paper trades use **real observed Kalshi quotes**. Every paper record carries `simulated=True`, both in the
database and in the UI.

## Order lifecycle
1. The unified decision engine emits `TRADE` with a side, a whole-contract quantity, and a limit. The limit is the
   worst ask level it is willing to take.
2. Duplicate guards run before an order is created:
   - The client order id is deterministic (`kqtp-` + SHA1 of decision id, ticker and side), so the same decision
     can never create two orders.
   - Only one pending order is allowed per market and side.
   - A 120 s cooldown applies per market and side.
   - The emergency stop blocks new orders.
3. **Latency:** the order waits `KQT_PAPER_LATENCY_MS` (default 500 ms).
4. **Risk re-check:** risk limits are re-evaluated at fill time, excluding the order's own reservation.
5. **Execution:** the order walks the *current* observed ask ladder (YES asks are 1 − NO bids) at prices ≤ the
   limit. Only displayed depth fills.
   - **Partial fills** are allowed. The remainder is cancelled (immediate-or-cancel).
   - The order is **rejected** if nothing is available at ≤ the limit, or if the book is unsynced.
6. **Fees** (official Kalshi Fee Schedule 7.7.26 plus docs `fee_rounding`):
   - Each price level is a separate exchange fill with trade fee = ceil to $0.000001 of `0.07 × M × C × P × (1−P)`,
     where M = 1 for these series.
   - Kalshi's per-order fee accumulator makes the order's total converge to one equivalent fill. So the order's
     summed cost plus trade fees is rounded **once**, up to $0.01. This reproduces the official fee table exactly.
   - Per-level `paper_fills.fee` rows store the unrounded trade fee. `paper_orders.fees` stores the rounded total.
   - Fix 2026-11-23: earlier code rounded per level, overstating multi-level fills by up to 1¢ per extra level.
     One order was affected (KXETHD-26NOV2223-T1724.99: $1.52 recorded vs $1.51 correct). The record was left
     as written.
7. **Settlement:** uses Kalshi's official `result` from `GET /markets/{ticker}`. Payout is $1 per winning
   contract. Realized P&L = payout − total cash out.

## Known limitations (could bias paper results optimistically)
- No queue-position or maker (resting order) simulation. All paper orders are takers.
- Hidden or iceberg liquidity and other traders' reactions are not modelled.
- The post-latency book only partly captures competition for the same liquidity.
- Our own paper fills don't consume the book. Repeated entries are limited by the cooldown and the risk caps.
- When the Kalshi WebSocket is unavailable, books come from REST polls every 10 s. Those books can be up to 30 s
  old before they are invalidated.
- Fees follow the official Kalshi Fee Schedule (7.7.26). Rounding uses cents, which matches the official table and
  is conservative versus the schedule text's "centicent" (`KQT_BALANCE_PRECISION`).
