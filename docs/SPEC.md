# SPEC: Did the feed break, and can you prove it?

Source of truth for what the app does. Layout and conventions are in `docs/ARCHITECTURE.md`; checks are in `docs/ACCEPTANCE.md`.

## 1. What the demo proves

A feed handler that does not trust its feed can name what broke, show the numbers that prove it, and measure itself honestly: against faults it planted, and against a run where nothing was planted.

### The problem

A trading desk acts on the exchange's trade feed. If trades go missing, the desk's positions are wrong, and nobody finds out until end-of-day reconciliation, when the loss is booked. The watchdog sits between feed and desk. For every trade it asks six questions: did this arrive in sequence, are any missing, has the feed gone quiet, is it a repeat, is the price far from where it has been, is the size far from normal. When one is true it writes an incident a human can judge in one glance. Every incident carries the evidence that triggered it, so a reviewer can accept or reject it without a terminal.

### Claims it makes, and the evidence for each

| Claim | Evidence on the page |
|---|---|
| It catches planted faults | Score panel: precision, recall, mean delay, faults injected, computed from the last injection run |
| It stays quiet on healthy data | Uninjected runs: the clean replay and the live feed, each with its own incident count |
| Every alert is judgeable | Incident table: event time, detection time, delay in ms, full evidence, accept/reject |
| A human is counted in | Reviewed precision `(incidents - rejected) / incidents` |

## 2. Data source

| Item | Value |
|---|---|
| Stream | `wss://data-stream.binance.vision/ws/btcusdt@trade` |
| Why this host | `api.binance.com` returns HTTP 451 from some hosting regions; the market-data host serves the same public stream |
| REST fallback | `https://data-api.binance.vision/api/v3/trades?symbol=BTCUSDT&limit=1000` (URL recorded, **not wired in**; see decisions #17) |
| Limits | websocket up to 5 incoming messages per second, 1024 streams per connection, cut after 24 hours |

Trade message fields used: `t` trade id (sequential per symbol, the backbone of gap detection), `p` price, `q` quantity, `T` trade time (ms), `s` symbol, `m` buyer is maker.

Normalised on ingest to: `id` (int), `price` (float), `qty` (float), `ts` (int, ms), `symbol`, `buyer_maker`.

- Reconnect with exponential backoff from 1 s to 30 s. A reconnect is a **feed boundary**: start a fresh sequence check; it is not a missing-trades incident.
- Never trust arrival time. Every rule uses `T`.
- Record 95 s of the stream to `data/stream_btcusdt.jsonl` on first run (one JSON object per line) so every later run can replay offline. The recording is written to a temp file and renamed, so a half-recorded file is never used.

## 3. Database

The schema is applied by the app, idempotently, on every start (`CREATE ... IF NOT EXISTS`). Postgres 16.

```sql
CREATE TABLE runs (
    id         bigserial PRIMARY KEY,
    mode       text NOT NULL CHECK (mode IN ('live','replay_clean','injection')),
    symbol     text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    ended_at   timestamptz,
    trades     integer NOT NULL DEFAULT 0,
    series     jsonb NOT NULL DEFAULT '[]',   -- downsampled [ts_ms, price], at most ~1200 points
    meta       jsonb NOT NULL DEFAULT '{}',   -- seed, source, stream
    flow       jsonb NOT NULL DEFAULT '{}'    -- {"w": bucket seconds, "b": [[start_sec, trades], ...]}
);
CREATE TABLE trades (                          -- the primary key IS the deduplication
    symbol text NOT NULL, trade_id bigint NOT NULL,
    price numeric(18,8) NOT NULL, qty numeric(18,8) NOT NULL,
    traded_at timestamptz NOT NULL,            -- the exchange's clock, T
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (symbol, trade_id)
);
CREATE INDEX trades_traded_at_idx ON trades (traded_at);
CREATE TABLE incidents (
    id bigserial PRIMARY KEY,
    run_id bigint NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    code text NOT NULL CHECK (code IN ('MISSING_TRADES','STALE_FEED','OUT_OF_ORDER',
                                        'DUPLICATE_TRADE','PRICE_SPIKE','VOLUME_SPIKE')),
    symbol text NOT NULL,
    severity text NOT NULL CHECK (severity IN ('high','medium','low')),
    event_time  timestamptz NOT NULL,          -- when the fault happened
    detected_at timestamptz NOT NULL,          -- when the system knew
    delay_ms integer NOT NULL CHECK (delay_ms >= 0),
    evidence jsonb NOT NULL,
    dedupe_key text NOT NULL,                  -- code:symbol:anchor
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','accepted','rejected')),
    suppressed integer NOT NULL DEFAULT 0
);
CREATE INDEX incidents_event_time_idx ON incidents (event_time);
CREATE INDEX incidents_code_idx       ON incidents (code, detected_at DESC);
CREATE INDEX incidents_dedupe_idx     ON incidents (dedupe_key, detected_at DESC);
CREATE TABLE review_tokens (                   -- one single-use review token, minted from the run page
    id bigserial PRIMARY KEY,
    token_hash text NOT NULL UNIQUE,           -- sha256 of the six characters; the plaintext is never stored
    run_id bigint NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,                       -- set when spent, in the same transaction as the review
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX review_tokens_run_idx ON review_tokens (run_id);
CREATE TABLE alerts (
    id bigserial PRIMARY KEY,
    run_id bigint NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    incident_id bigint NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    code text NOT NULL,
    status text NOT NULL CHECK (status IN ('sent','suppressed')),
    reason text NOT NULL,
    fired_at timestamptz NOT NULL,             -- exchange clock, same as the incident
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX alerts_rate_idx ON alerts (run_id, code, fired_at DESC);
CREATE TABLE scores (
    id bigserial PRIMARY KEY,
    run_id bigint NOT NULL UNIQUE REFERENCES runs (id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    faults integer NOT NULL, detections integer NOT NULL, explained integer NOT NULL,
    precision double precision NOT NULL, recall double precision NOT NULL,
    mean_delay_ms double precision NOT NULL, median_delay_ms double precision NOT NULL,
    per_rule jsonb NOT NULL, cases jsonb NOT NULL
);
```

Why these types: `timestamptz` so event time and detection time cannot be compared in the wrong zone; `numeric` for prices; `jsonb` for evidence so it stays queryable; `CHECK` on code and severity so a typo cannot become a new class of incident.

The authoritative copy of the schema is `app/db.py`. If this file and that one disagree, `app/db.py` is what runs; fix this file.

## 4. The six detectors

State is kept per symbol and per feed boundary. Trades are consumed in arrival order.

| # | Code | Fires when | Anchor (for `dedupe_key` and matching) | Severity |
|---|---|---|---|---|
| 1 | MISSING_TRADES | `id > highest_seen + 1`. Evidence: missing range, count, last good id, revealing id | first missing id | high |
| 2 | STALE_FEED | silence over **5,000 ms**, by either path below | id of the last good trade | high |
| 3 | OUT_OF_ORDER | `id` is more than **2** behind the highest seen. Evidence: ids behind | the trade id | medium |
| 4 | DUPLICATE_TRADE | the id was already ingested (database insert returned nothing, or id seen in memory) | the trade id | low |
| 5 | PRICE_SPIKE | price differs from the median of the last **200** trades by more than **25 bps**, median taken before the trade is added; both directions | the trade id | high |
| 6 | VOLUME_SPIKE | notional is over **100x** the 200-trade median notional **and** over **$100,000** | the trade id | medium |

- **MISSING_TRADES is exact, not statistical.** Event time is the trade time of the last good trade before the gap; delay runs from there.
- **STALE_FEED has two paths.** Event-time: the next trade reveals the gap (delay equals the silence). Wall-clock: a once-per-second tick on a monotonic clock catches the silence while it is happening (live only). Once the tick has fired for a silence, the next trade does not raise a second one.
- **OUT_OF_ORDER:** adjacent reordering is transport jitter, so the tolerance is 2 ids. Event time is the late trade's own time, detection time is the latest time seen.
- **Spike rules** only run on in-order trades and only once 50 trades are in the window. Window clears at a feed boundary.
- **Volume floor:** on BTCUSDT the median print is about $5, so a relative rule alone fires on ordinary size. A 60x rule with no floor produced 134 incidents on a clean 90-second replay. Every relative rule keeps an absolute floor beside it.
- **Threshold discipline:** set every threshold from a measured distribution and check it against the clean replay before believing it. Measured on the first recording: 1,786 trades, ids strictly +1, inter-trade gap p99 1.3 s and max 3.35 s, price move against the 200-trade median at most 2.2 bps, notional p50 $5.3, p99 $7.7k, max $95.7k.

A reconnect calls `boundary()`: sequence state, rolling windows and the stale flag reset. Duplicate memory is kept.

## 5. The evidence model

An incident is a row a human reads, not a log line.

| Field | Meaning |
|---|---|
| `code`, `severity` | one of the six, constrained |
| `run_id`, `symbol` | which stream it belongs to |
| `event_time` | when the fault happened, on the exchange clock: gap start, last good trade before a silence, the spiking trade |
| `detected_at` | when the system knew: the trade that revealed it, or the tick that noticed |
| `delay_ms` | `detected_at - event_time`, never negative, always event time |
| `evidence` | the numbers: missing range and count; silence ms and last trade id; trade id and ids behind; price, median and bps; notional, median and multiple |
| `status` | `open`, `accepted` or `rejected`, set by a human from the report |
| `suppressed` | repeats of the same incident folded into this row |

Reviewed precision for a run: `(incidents - rejected) / incidents`.

## 6. Alerting

One alert per incident, written to `alerts` and printed to the process log. Nothing external is paged.

1. **Dedupe:** if an incident with the same `dedupe_key` in the same run has `detected_at` within **120 s** before this one, increment its `suppressed`, write an alert row with status `suppressed` pointing at the original, and create no new incident row. One lookup on `incidents_dedupe_idx`.
2. **Rate limit:** at most **6 sent alerts per code per run per 5 minutes**. Over the limit, the incident row is still created (it is real) and its alert is written as `suppressed` with reason `rate limit`.
3. Both windows use the exchange clock (`detected_at`), so a replay behaves the same as a live run.

## 7. Fault injector and score

Take the recording, corrupt it in named ways, keep the ground truth, replay through the same detector, match detections back to faults.

### Twelve faults, two of each kind

| Fault | What is done | Primary code | Also legitimately produces |
|---|---|---|---|
| missing | drop a contiguous run of 25, 60 or 90 trades | MISSING_TRADES | a STALE_FEED if the dropped span lasted over 5 s (counted as unexplained) |
| stale | drop every trade in a 9-12 s window | STALE_FEED | MISSING_TRADES for the id gap |
| duplicate | emit one trade twice, back to back | DUPLICATE_TRADE | |
| reorder | hold one trade back by 15 or 40 positions | OUT_OF_ORDER | MISSING_TRADES for the one-id gap left behind |
| price spike | multiply one price by 1.004, 1.0055 or 0.996 (40-55 bps) | PRICE_SPIKE | |
| volume spike | resize one quantity so notional is $220,000 or $380,000 | VOLUME_SPIKE | |

Placement is deterministic per seed: start after 120 trades, at least 45 clean trades between faults, spacing drawn from the slack that is left. A layout that does not fit is retried with a derived sub-seed (`seed:k`, up to 200 tries). Only if none fits does it raise "recording too short".

### Matching and scoring

```
a detection matches a fault when its code is in the fault's expected codes
  and its anchor falls inside the fault's id window
a fault is CAUGHT when a matching detection carries the fault's own (primary) code
recall    = faults caught / faults
precision = detections explained by some fault / all detections (incident rows)
delay     = delay_ms of the earliest primary matching detection, per fault
```

- Id window: the dropped id range for `missing`; the dropped range plus the last good id for `stale`; the single trade id for the rest.
- Secondary detections (the id gap behind a stale window or a reorder) count as explained for precision but cannot stand in for the rule that was supposed to fire. They are listed in the per-fault table, not averaged away.
- Per-rule table: injected, caught, mean delay.
- **Stale delay is bounded below by the threshold.** You cannot notice a silence before it has lasted 5 s; reporting less would be a lie about the detector.
- Rejections never change precision-against-truth; they change reviewed precision.
- **Why faults and detections differ.** A fault can own more than one detection (a stale window and a reorder each leave an id gap, reported by MISSING_TRADES as well as by their own rule). Both count as explained. Only a detection no fault accounts for is unexplained and lowers precision. The run page prints this rule, with the run's counts, beside the precision figure.
- **Mean delay is stale-weighted.** STALE_FEED fires only after 5 s of silence, so its delay is the silence. The score shows mean, median, mean without STALE_FEED, and the per-rule means.

## 8. The live run, nothing injected

- On every process start a new run of mode `live` is created. Trades go to `trades` (through `ON CONFLICT DO NOTHING RETURNING`) and, one JSON object per line, to `data/live_btcusdt.jsonl`.
- Incidents are written to the same database, tagged with that run.
- Shown beside the score as its own card: trades consumed, incidents raised, alerts sent, suppressed.
- The **clean replay** is the same recording with nothing injected: the same measurement without the network.
- Report both numbers even when unflattering. A watchdog that stays quiet on clean data is the claim; the clean run is the evidence.

## 9. Screens

All pages are server-rendered Jinja, dark high-contrast theme, no JavaScript. The dashboard refreshes with a `<meta http-equiv="refresh">` every 5 s.

### `GET /` dashboard, in this order

1. Status pills: feed connected, live trades, age of the last trade, disconnects.
2. **Live trade flow:** trades per second over the last 5 minutes, current rate and peak.
3. **Score, last injection run:** four tiles (precision with reviewed precision beneath, recall, mean delay with median, faults injected), a six-cell caught/injected strip, and the **Inject and score** button.
4. **Uninjected runs:** cards for the live feed and the clean replay (zero incidents turns green), then a table of recent runs.
5. **Alert log:** time, run, rule, sent or suppressed, why, link to the incident.

### `GET /runs/{id}` run report, in this order

1. Header pills: trades, incidents, reviewed precision. Score tiles for injection runs.
2. **Price path:** SVG polyline for the whole stream; every incident drawn as a dashed vertical line and a dot at its **event time**, coloured by rule, linking to its table row.
3. **Trade flow:** trades per second on the same time axis with the same incident markers (a dip is missing trades, a flat gap is silence).
4. Rule legend with counts.
5. **Incident table**, capped at 500 rows by event time: detected time, rule and severity, event time, delay, evidence as labelled fields, folded count, review controls.
6. For injection runs: **per-fault table** with parameters, id window, caught, delay, and every detection listed beside it.

### Other routes

| Method | Path | Purpose |
|---|---|---|
| POST | `/review/token` | mint one single-use token for a run (form field `run_id`), redirect (303) to that run with the token in the query string, shown once |
| POST | `/incidents/{id}/{accepted\|rejected\|open}` | set review status; **requires a single-use token** in the form body (`token`), else 403; spent 409; wrong run 404; redirect (303) back to the run |
| POST | `/inject` | new seed, plant 12 faults, replay, score, redirect to the run |
| GET | `/health` | `{"ok": true, ...}` after `SELECT 1`, with feed state |

## 10. Review tokens and reset

- Review actions need a **single-use token**, minted from the run page. `POST /review/token` with a run id returns six characters from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789` (no 0/O, no 1/I), stores only their SHA-256 in `review_tokens` with the run it belongs to and a ten-minute expiry, and redirects to the run page, which prints the plaintext once.
- `POST /incidents/{id}/{accepted|rejected|open}` takes the token in the form body: 403 when it is missing or unknown, 409 when it is already spent, 403 when it has expired, 404 when the incident is not in the token's run. A refused action does not spend the token. The claim (`used_at`) and the status change are one transaction with the token row locked `FOR UPDATE`, so two posts with the same token cannot both succeed.
- The plaintext is never stored, so the page cannot show it again: a reviewer mints a new token for each decision. After minting, every row's form is prefilled with it.
- Minting is capped at ten a minute per IP, counted in process memory (one uvicorn worker, so a restart clears the count).
- There is no `REVIEW_TOKEN` in `.env`, no unlock form and no review cookie; `run.py` writes no secret. `/inject` and the read pages are not gated.
- `python reseed.py` prints what it would delete and deletes nothing. `python reseed.py --confirm` truncates `runs`, `incidents`, `alerts`, `scores` and `review_tokens` (an explicit list, no `CASCADE`; ids restart at 1; the schema, `trades`, the recording and the live log are untouched) and re-seeds the clean replay and one injection run (seed 7). It refuses to delete while the app is listening on its port and is never called on startup.

## 11. Out of scope: do not build

- More than one symbol or venue; multi-venue arbitration.
- Users, roles, or any authentication beyond a single-use review token.
- Real notification channels (email, chat, pager).
- Partitioning, or any pruning of old runs, incidents or alerts. (`deploy/trim.sh` trims only the `trades` table and the live log, by hand or host cron; the app never does.)
- Calibrating thresholds beyond the measured sample.
- Any prediction, forecasting or learned component.
- JavaScript, a chart library, or a build step.
- Wiring the REST fallback.
