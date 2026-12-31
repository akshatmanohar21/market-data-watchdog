# ARCHITECTURE

Python implementation of `docs/SPEC.md`. Small on purpose: readable in one sitting, about twenty minutes.

## Stack

| Concern | Choice |
|---|---|
| Language | Python 3.10+ (built and run on 3.11) |
| Web | FastAPI served by uvicorn, one process, one port |
| Templates | Jinja2, server-rendered, hand-written SVG charts |
| Feed | `websockets` client |
| Database | PostgreSQL 16 in Docker |
| Driver | `psycopg` 3 (sync, binary), plain SQL strings, one connection per request or per run |
| Packaging | `requirements.txt`, `docker-compose.yml` for the database only |

No ORM, no query builder, no migration tool, no JavaScript, no chart library, no CSS framework, no build step.

## Repository layout

```
market-data-watchdog/
  README.md
  run.py                  # the one command
  reseed.py               # clear runs, incidents, alerts, scores, reviews; re-seed
  deploy/trim.sh          # optional, host cron: delete old trades rows, cut the live log
  .github/workflows/deploy.yml   # checks on PRs; deploy on push to main or by hand
  requirements.txt
  docker-compose.yml      # postgres:16 on 127.0.0.1:5433, named volume, healthcheck
  .env.example            # DATABASE_URL, PORT, SYMBOL (local defaults only)
  app/
    config.py             # reads .env, derives stream URL, paths
    feed.py               # websocket reader, normalise, JSONL record/read, BOUNDARY sentinel
    detectors.py          # PURE: Detector + Incident, the six rules and thresholds
    db.py                 # schema, wait_for_db, Store (ingest, alerting, series/flow), create_run
    injector.py           # corrupt a recording, keep ground truth
    scoring.py            # match detections to faults; precision, recall, delay, per-rule
    services.py           # ensure_recording, clean_replay, injection_run, seed_if_empty, live thread
    web.py                # routes, chart geometry, filters
  templates/
    base.html             # theme (CSS variables), layout
    dashboard.html
    report.html
  data/
    stream_btcusdt.jsonl  # the recording (keep it with the repo so a clone replays offline)
    live_btcusdt.jsonl    # appended by the live run
  docs/ ...
```

## Module responsibilities and boundaries

- **`detectors`** imports only the standard library. No database, no network, no clock. Input: a `Trade`, optionally the database's "was this new" answer and a monotonic receive time. Output: a list of `Incident` (code, event ms, detected ms, evidence, anchor). It owns every threshold.
- **`feed`** turns Binance messages into `Trade` and yields a `BOUNDARY` sentinel after each dropped connection. Reconnect backoff lives here. It knows nothing about detection.
- **`db.Store`** is the only writer of `trades`, `incidents` and `alerts`. For each trade it: inserts into `trades` when storing is on (`ON CONFLICT DO NOTHING RETURNING`), calls the detector, and for each incident runs the cooldown and rate-limit logic and writes the incident and alert rows. It also keeps the bounded price series and trade-flow buckets, saved with `save()`. One `Store` per run and per thread.
- **`injector`** takes a list of trades and a seed and returns `(corrupted trades, cases)`. Deterministic per seed. It never touches the database.
- **`scoring`** takes incident rows and cases and returns the score. Pure.
- **`services`** composes the above: seeding, replays, injection runs, and the live feed thread (own asyncio loop, own `Store`).
- **`web`** handlers are thin: query, shape, render. Chart geometry (`bars`, the price path) is computed in Python and drawn by the templates. No rules live here.

## Conventions

- **Time:** exchange time `T` in milliseconds inside the detector; `timestamptz` in the database. Convert once, at the `Store` boundary (`ms_to_dt`).
- **Prices:** `float` inside the detector (per the brief's normalisation), `numeric(18,8)` in Postgres. Nothing in the detector is used to settle money.
- **Dedupe is the database's job** for trades (primary key), and an index lookup for alerts (`incidents_dedupe_idx`).
- **Transactions:** the connection is in autocommit; each statement is atomic. One invariant needs more than that: spending a review token and changing the incident's status happen in one `with c.transaction()` block, with the token row locked `FOR UPDATE`, so the same token cannot review two incidents.
- **Errors:** an unreachable database fails startup after 30 s with a clear message. A failed live connection is retried forever with backoff; the dashboard shows the last error. A seed that cannot be placed raises, and the `/inject` endpoint retries sub-seeds first.
- **HTML:** Jinja auto-escaping on. The only `Markup` is built from escaped values in the `chips` filter.
- **Comments:** only where the reason is non-obvious (why a floor sits beside a relative rule, why a boundary resets the window).

## Startup flow (`python run.py`)

0. Nothing to prepare: there is no secret to generate. Review tokens are minted from the run page and stored hashed.
1. `wait_for_db(30)`: retry until Postgres accepts a connection or raise.
2. `init_schema()`: idempotent DDL, safe to run on every start.
3. `ensure_recording()`: if `data/stream_btcusdt.jsonl` is missing or empty, record 95 s from the live stream to a temp file and rename it.
4. `seed_if_empty()`: if there is no clean replay or injection run, run a clean replay and one injection run with seed 7.
5. `start_live()`: daemon thread creating a new `live` run and consuming the websocket forever.
6. `uvicorn.run(app.web:app, host 0.0.0.0, port from .env)`.

A second start does not re-seed and does not lose incidents. Each start adds one new live run.

## Live thread

One asyncio loop in a daemon thread. Per trade: append to the live JSONL, `Store.feed` (insert, detect, write), update the shared `LIVE` dict (trade count, last trade time, rolling per-second flow). A once-per-second task calls `Store.tick` (stale wall-clock path) and, every 5 s, `Store.save` (trade count, series, flow). The web threads only read `LIVE` and the database.

## Routes

See `docs/SPEC.md` section 9.

## Testing strategy

The project ships no test suite; verification is by running the app against the checks in `docs/ACCEPTANCE.md`. The one-off scripts used during the build, which were not kept, covered:

- clean replay of the recording gives 0 incidents;
- injection over 2,000 seeds always places 12 faults;
- duplicate insert changes nothing and raises a duplicate incident;
- cooldown folds repeats and increments `suppressed`;
- the rate limit sends 6 and suppresses the rest;
- the stale tick fires once and the next trade does not repeat it;
- a reconnect boundary does not raise a missing-trades incident;
- `EXPLAIN` on 100,000 synthetic incidents uses the brief's indexes for the capped run query and the per-code query.

Turning those into a committed `tests/` directory is the obvious next step and is not built.
