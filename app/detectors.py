"""Six stateful detectors per symbol. All rules use exchange trade time T, never arrival time
(the one exception is the live wall-clock tick, which measures silence on a monotonic clock)."""
from collections import deque
from dataclasses import dataclass, field
from statistics import median

# Thresholds, from the brief
STALE_MS = 5000          # > 5,000 ms without a trade
OOO_TOLERANCE = 2        # > 2 ids behind the highest seen
PRICE_BPS = 25           # vs rolling median of last 200 trades
VOLUME_MULT = 100        # x rolling median notional ...
VOLUME_FLOOR = 100_000   # ... AND an absolute floor in USD
WINDOW = 200
WARMUP = 50              # trades needed in the window before spike rules may fire
SEEN_IDS = 20_000        # bounded memory for duplicate detection

SEVERITY = {
    "MISSING_TRADES": "high",
    "STALE_FEED": "high",
    "PRICE_SPIKE": "high",
    "OUT_OF_ORDER": "medium",
    "VOLUME_SPIKE": "medium",
    "DUPLICATE_TRADE": "low",
}
CODES = tuple(SEVERITY)


@dataclass
class Incident:
    code: str
    symbol: str
    event_ms: int       # when the fault happened (exchange clock)
    detected_ms: int    # when the system knew (exchange clock)
    evidence: dict
    anchor: int         # trade id / range start / last good trade id; feeds dedupe_key and matching
    severity: str = field(init=False)

    def __post_init__(self):
        self.severity = SEVERITY[self.code]
        self.detected_ms = max(self.detected_ms, self.event_ms)  # delay is never negative

    @property
    def delay_ms(self) -> int:
        return self.detected_ms - self.event_ms

    @property
    def dedupe_key(self) -> str:
        return f"{self.code}:{self.symbol}:{self.anchor}"


class Detector:
    def __init__(self, symbol: str):
        self.symbol = symbol
        self.seen = set()
        self.seen_order = deque()
        self.prices = deque(maxlen=WINDOW)
        self.notionals = deque(maxlen=WINDOW)
        self.boundary()

    # A reconnect is a feed boundary, not a missing-trades incident: start a fresh sequence check.
    def boundary(self):
        self.hi = None          # highest trade id seen since the boundary
        self.hi_ts = None       # event time of that trade
        self.max_ts = None      # latest event time seen
        self.stale_fired = False
        self.last_recv = None   # monotonic seconds of last arrival (live only)
        self.prices.clear()
        self.notionals.clear()

    def _remember(self, tid):
        self.seen.add(tid)
        self.seen_order.append(tid)
        if len(self.seen_order) > SEEN_IDS:
            self.seen.discard(self.seen_order.popleft())

    def on_trade(self, t, is_new=None, recv_mono=None):
        """is_new: result of the database insert (ON CONFLICT DO NOTHING RETURNING), if one was done."""
        out = []
        sym = self.symbol
        if is_new is False or t.id in self.seen:
            ref = self.max_ts if self.max_ts is not None else t.ts
            out.append(Incident("DUPLICATE_TRADE", sym, t.ts, ref,
                                {"trade_id": t.id, "price": t.price, "qty": t.qty,
                                 "note": "second copy absorbed by the unique key; nothing changed"}, t.id))
            return out
        self._remember(t.id)
        self.last_recv = recv_mono

        # STALE_FEED, event-time path: the silence is revealed by this trade
        if self.max_ts is not None:
            gap = t.ts - self.max_ts
            if gap > STALE_MS and not self.stale_fired:
                out.append(Incident("STALE_FEED", sym, self.max_ts, t.ts,
                                    {"silence_ms": gap, "threshold_ms": STALE_MS, "last_trade_id": self.hi,
                                     "revealed_by_trade_id": t.id, "path": "event-time"}, self.hi))
        self.stale_fired = False

        in_order = self.hi is None or t.id > self.hi
        if self.hi is not None:
            if t.id > self.hi + 1:  # MISSING_TRADES: exact, not statistical
                start, end = self.hi + 1, t.id - 1
                out.append(Incident("MISSING_TRADES", sym, self.hi_ts, t.ts,
                                    {"missing_from": start, "missing_to": end, "count": end - start + 1,
                                     "last_good_trade_id": self.hi, "revealed_by_trade_id": t.id}, start))
            elif t.id < self.hi:
                behind = self.hi - t.id
                if behind > OOO_TOLERANCE:
                    out.append(Incident("OUT_OF_ORDER", sym, t.ts, self.max_ts,
                                        {"trade_id": t.id, "highest_seen_id": self.hi,
                                         "ids_behind": behind, "tolerance": OOO_TOLERANCE}, t.id))

        if in_order:
            if len(self.prices) >= WARMUP:
                med = median(self.prices)
                bps = abs(t.price - med) / med * 1e4
                if bps > PRICE_BPS:
                    out.append(Incident("PRICE_SPIKE", sym, t.ts, t.ts,
                                        {"trade_id": t.id, "price": t.price, "median_200": round(med, 8),
                                         "bps": round(bps, 2), "threshold_bps": PRICE_BPS,
                                         "direction": "up" if t.price > med else "down"}, t.id))
                nmed = median(self.notionals)
                notional = t.price * t.qty
                if nmed > 0 and notional > VOLUME_MULT * nmed and notional > VOLUME_FLOOR:
                    out.append(Incident("VOLUME_SPIKE", sym, t.ts, t.ts,
                                        {"trade_id": t.id, "notional": round(notional, 2),
                                         "median_notional": round(nmed, 2),
                                         "multiple": round(notional / nmed, 1),
                                         "thresholds": f">{VOLUME_MULT}x and >${VOLUME_FLOOR:,}"}, t.id))
            self.hi, self.hi_ts = t.id, t.ts
        self.prices.append(t.price)
        self.notionals.append(t.price * t.qty)
        self.max_ts = t.ts if self.max_ts is None else max(self.max_ts, t.ts)
        return out

    def on_tick(self, now_mono):
        """STALE_FEED, wall-clock path: called once per second while live, catches silence as it happens."""
        if self.max_ts is None or self.last_recv is None or self.stale_fired:
            return []
        silence_ms = int((now_mono - self.last_recv) * 1000)
        if silence_ms > STALE_MS:
            self.stale_fired = True
            return [Incident("STALE_FEED", self.symbol, self.max_ts, self.max_ts + silence_ms,
                             {"silence_ms": silence_ms, "threshold_ms": STALE_MS, "last_trade_id": self.hi,
                              "path": "wall-clock tick"}, self.hi)]
        return []
