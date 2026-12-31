import time
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id         bigserial PRIMARY KEY,
    mode       text        NOT NULL CHECK (mode IN ('live','replay_clean','injection')),
    symbol     text        NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    ended_at   timestamptz,
    trades     integer     NOT NULL DEFAULT 0,
    series     jsonb       NOT NULL DEFAULT '[]',   -- downsampled [ts_ms, price] for the price path
    meta       jsonb       NOT NULL DEFAULT '{}'
);
ALTER TABLE runs ADD COLUMN IF NOT EXISTS flow jsonb NOT NULL DEFAULT '{}';  -- trades per time bucket
CREATE TABLE IF NOT EXISTS trades (
    symbol      text          NOT NULL,
    trade_id    bigint        NOT NULL,
    price       numeric(18,8) NOT NULL,
    qty         numeric(18,8) NOT NULL,
    traded_at   timestamptz   NOT NULL,
    received_at timestamptz   NOT NULL DEFAULT now(),
    PRIMARY KEY (symbol, trade_id)
);
CREATE INDEX IF NOT EXISTS trades_traded_at_idx ON trades (traded_at);
CREATE TABLE IF NOT EXISTS incidents (
    id          bigserial PRIMARY KEY,
    run_id      bigint      NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    code        text        NOT NULL CHECK (code IN ('MISSING_TRADES','STALE_FEED',
                              'OUT_OF_ORDER','DUPLICATE_TRADE','PRICE_SPIKE','VOLUME_SPIKE')),
    symbol      text        NOT NULL,
    severity    text        NOT NULL CHECK (severity IN ('high','medium','low')),
    event_time  timestamptz NOT NULL,
    detected_at timestamptz NOT NULL,
    delay_ms    integer     NOT NULL CHECK (delay_ms >= 0),
    evidence    jsonb       NOT NULL,
    dedupe_key  text        NOT NULL,
    status      text        NOT NULL DEFAULT 'open'
                            CHECK (status IN ('open','accepted','rejected')),
    suppressed  integer     NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS incidents_event_time_idx ON incidents (event_time);
CREATE INDEX IF NOT EXISTS incidents_code_idx       ON incidents (code, detected_at DESC);
CREATE INDEX IF NOT EXISTS incidents_dedupe_idx     ON incidents (dedupe_key, detected_at DESC);
CREATE TABLE IF NOT EXISTS review_tokens (
    id         bigserial   PRIMARY KEY,
    token_hash text        NOT NULL UNIQUE,   -- sha256 of the six characters; the plaintext is never stored
    run_id     bigint      NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    used_at    timestamptz,                   -- set when spent, in the same transaction as the review
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS review_tokens_run_idx ON review_tokens (run_id);
CREATE TABLE IF NOT EXISTS alerts (
    id          bigserial PRIMARY KEY,
    run_id      bigint      NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    incident_id bigint      NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    code        text        NOT NULL,
    status      text        NOT NULL CHECK (status IN ('sent','suppressed')),
    reason      text        NOT NULL,
    fired_at    timestamptz NOT NULL,            -- exchange clock, same clock as the incident
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS alerts_rate_idx ON alerts (run_id, code, fired_at DESC);
CREATE TABLE IF NOT EXISTS scores (
    id            bigserial PRIMARY KEY,
    run_id        bigint      NOT NULL UNIQUE REFERENCES runs (id) ON DELETE CASCADE,
    created_at    timestamptz NOT NULL DEFAULT now(),
    faults        integer     NOT NULL,
    detections    integer     NOT NULL,
    explained     integer     NOT NULL,
    precision     double precision NOT NULL,
    recall        double precision NOT NULL,
    mean_delay_ms double precision NOT NULL,
    median_delay_ms double precision NOT NULL,
    per_rule      jsonb       NOT NULL,
    cases         jsonb       NOT NULL
);
"""

COOLDOWN_S = 120
RATE_LIMIT = 6
RATE_WINDOW_S = 300


def connect():
    return psycopg.connect(config.DATABASE_URL, autocommit=True, row_factory=dict_row)


def wait_for_db(timeout=30):
    end = time.time() + timeout
    err = None
    while time.time() < end:
        try:
            with connect():
                return
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(1)
    raise RuntimeError(f"database not reachable after {timeout}s: {err}")


def init_schema():
    with connect() as c:
        c.execute(SCHEMA)


def ms_to_dt(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


class Store:
    """Ingest + alerting for one run. Not thread-safe; one Store per thread."""

    def __init__(self, run_id, symbol, store_trades):
        from .detectors import Detector
        self.c = connect()
        self.run_id, self.symbol, self.store_trades = run_id, symbol, store_trades
        self.det = Detector(symbol)
        self.n = 0
        self.incidents = []      # (incident id or None, Incident) created in this session
        self.alerts_sent = 0
        self.alerts_suppressed = 0
        self.series = []
        self._stride, self._k = 1, 0
        self.flow, self.flow_w = {}, 1   # bucket start (s) -> trades; width doubles when too long

    # --- price path, bounded: keep every `stride`th trade, halve when too long
    def _series(self, t):
        self._k += 1
        if self._k % self._stride == 0:
            self.series.append([t.ts, t.price])
            if len(self.series) > 1200:
                self.series = self.series[::2]
                self._stride *= 2

    def _flow(self, t):
        sec = t.ts // 1000
        k = sec - sec % self.flow_w
        self.flow[k] = self.flow.get(k, 0) + 1
        if len(self.flow) > 1500:
            self.flow_w *= 2
            merged = {}
            for b, n in self.flow.items():
                nb = b - b % self.flow_w
                merged[nb] = merged.get(nb, 0) + n
            self.flow = merged

    def feed(self, t, recv_mono=None):
        is_new = None
        if self.store_trades:
            row = self.c.execute(
                "INSERT INTO trades (symbol, trade_id, price, qty, traded_at) VALUES (%s,%s,%s,%s,%s) "
                "ON CONFLICT (symbol, trade_id) DO NOTHING RETURNING trade_id",
                (t.symbol, t.id, t.price, t.qty, ms_to_dt(t.ts))).fetchone()
            is_new = row is not None
        self.n += 1
        self._series(t)
        self._flow(t)
        for inc in self.det.on_trade(t, is_new, recv_mono):
            self.emit(inc)

    def tick(self, now_mono):
        for inc in self.det.on_tick(now_mono):
            self.emit(inc)

    def boundary(self):
        self.det.boundary()

    def emit(self, inc):
        c = self.c
        det_at, ev_at = ms_to_dt(inc.detected_ms), ms_to_dt(inc.event_ms)
        # alert dedupe: same key inside the cooldown, answered by one lookup on incidents_dedupe_idx
        prior = c.execute(
            "SELECT id FROM incidents WHERE run_id=%s AND dedupe_key=%s "
            "AND detected_at > %s - make_interval(secs => %s) AND detected_at <= %s "
            "ORDER BY detected_at DESC LIMIT 1",
            (self.run_id, inc.dedupe_key, det_at, COOLDOWN_S, det_at)).fetchone()
        if prior:
            c.execute("UPDATE incidents SET suppressed = suppressed + 1 WHERE id=%s", (prior["id"],))
            c.execute("INSERT INTO alerts (run_id, incident_id, code, status, reason, fired_at) "
                      "VALUES (%s,%s,%s,'suppressed',%s,%s)",
                      (self.run_id, prior["id"], inc.code,
                       f"repeat of {inc.dedupe_key} inside {COOLDOWN_S}s cooldown", det_at))
            self.alerts_suppressed += 1
            return
        iid = c.execute(
            "INSERT INTO incidents (run_id, code, symbol, severity, event_time, detected_at, delay_ms, "
            "evidence, dedupe_key) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (self.run_id, inc.code, inc.symbol, inc.severity, ev_at, det_at, inc.delay_ms,
             Jsonb(inc.evidence), inc.dedupe_key)).fetchone()["id"]
        sent = c.execute(
            "SELECT count(*) AS n FROM alerts WHERE run_id=%s AND code=%s AND status='sent' "
            "AND fired_at > %s - make_interval(secs => %s)",
            (self.run_id, inc.code, det_at, RATE_WINDOW_S)).fetchone()["n"]
        if sent >= RATE_LIMIT:
            status, reason = "suppressed", f"rate limit: {RATE_LIMIT} per code per {RATE_WINDOW_S // 60} min"
            self.alerts_suppressed += 1
        else:
            status, reason = "sent", "new incident"
            self.alerts_sent += 1
        c.execute("INSERT INTO alerts (run_id, incident_id, code, status, reason, fired_at) "
                  "VALUES (%s,%s,%s,%s,%s,%s)", (self.run_id, iid, inc.code, status, reason, det_at))
        self.incidents.append((iid, inc))
        if status == "sent":
            print(f"[alert] run {self.run_id} {inc.severity.upper()} {inc.code} {inc.evidence}", flush=True)

    def save(self, finished=False):
        self.c.execute(
            "UPDATE runs SET trades=%s, series=%s, flow=%s, updated_at=now(), "
            "ended_at=CASE WHEN %s THEN now() ELSE ended_at END WHERE id=%s",
            (self.n, Jsonb(self.series), Jsonb({"w": self.flow_w, "b": sorted(self.flow.items())}),
             finished, self.run_id))

    def close(self):
        self.c.close()


def create_run(mode, symbol, meta=None):
    with connect() as c:
        return c.execute("INSERT INTO runs (mode, symbol, meta) VALUES (%s,%s,%s) RETURNING id",
                         (mode, symbol, Jsonb(meta or {}))).fetchone()["id"]
