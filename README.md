# Market data watchdog: "Did the feed break, and can you prove it?"

A feed handler that does not trust its feed. It checks every Binance BTCUSDT trade against the one before it, names what broke with the evidence that proves it, and scores itself against faults it planted on purpose. Detection is six hand-written rules. There is no model, no training and no prediction in it.

The thing to judge is not the detection. It is the **measurement**: precision, recall and detection delay from planted faults, shown next to a run with nothing injected, so the false positives are on the record too.

**For a reviewer:** start with [`docs/REVIEW_GUIDE.md`](docs/REVIEW_GUIDE.md). It has a ten-minute path through the running app, a table of every claim with where to verify it, the places most worth challenging, and a list of the known weaknesses.

## Live instance

<http://13.207.170.126:8078/> (health check: `/health`)

It runs the same code as this repository on a small cloud server, with the live Binance feed attached. There is no login, so anything you do there (pressing **Inject and score**, accepting or rejecting incidents) is visible to the next person and stays until the demo is reset.

## The idea in four lines

- A trading desk acts on the exchange's trade feed. If trades go missing, positions are wrong and nobody finds out until reconciliation.
- The watchdog sits between feed and desk and asks six questions of every trade: in sequence? any missing? gone quiet? a repeat? price far from normal? size far from normal?
- When one answer is "yes" it writes an incident a person can judge at a glance: what broke, the numbers that prove it, when, and how long it took to notice.
- It then plants known faults in a real recording, replays it, and reports how many it caught.

## The six rules

| Rule | Fires when | Severity |
|---|---|---|
| MISSING_TRADES | the trade id jumps; reports the exact missing range and count | high |
| STALE_FEED | no trade for more than 5,000 ms (event-time path, plus a once-per-second wall-clock tick live) | high |
| OUT_OF_ORDER | a trade arrives more than 2 ids behind the highest seen | medium |
| DUPLICATE_TRADE | the same trade id arrives twice | low |
| PRICE_SPIKE | price is more than 25 bps from the median of the last 200 trades | high |
| VOLUME_SPIKE | notional is over 100x the 200-trade median **and** over $100,000 | medium |

Every rule uses the exchange trade time, never arrival time, so a slow consumer cannot look like a broken feed.

## What you see

- **Dashboard (`/`):** live feed status, a rolling trades-per-second graph, the score of the last injection run (precision, recall, mean delay, faults injected) with a per-rule table, the uninjected runs side by side, and the alert log. **Inject and score** replays the recording with 12 freshly planted faults.
- **Run report (`/runs/{id}`):** the price path with every incident drawn at its event time, a trades-per-second graph on the same axis, a rule legend with counts, the incident table (detected time, event time, delay, full evidence, accept/reject), and for injection runs a per-fault table.
- Rejecting an incident lowers the reviewed precision: `(incidents - rejected) / incidents`.

## Results at build time (29 Dec 2026)

| Run | Trades | Incidents |
|---|---|---|
| Clean replay of the recording | 2,981 | 0 |
| Injection run, seed 7 | 2,413 | 16, all 12 faults caught (precision 100%, mean delay 2,094 ms, median 0 ms) |
| Live feed, nothing injected, 11 minutes | 24,564 | 7, all VOLUME_SPIKE: genuine prints of $105k-$122k just over the floor |

Other seeds give other numbers. One seed produced a STALE_FEED that no planted fault explained (a 90-trade drop happened to leave a 5.1 s silence), and the score showed 94.1% precision instead of hiding it.

## Run it locally

```
docker compose up -d
python3.11 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
cp .env.example .env
python run.py
```

Open <http://localhost:8078>. `run.py` waits up to 30 s for the database, applies the schema, records 95 s of the live stream if no recording exists, seeds a clean replay and one injection run (only when there are none), starts the live feed and serves the dashboard. A second `python run.py` keeps your data and needs no network for the seeded runs.

Postgres is published on `127.0.0.1:5433` so it cannot collide with another local Postgres. Settings are in `.env`: `DATABASE_URL`, `PORT`, `SYMBOL`. Reset: `docker compose down -v && docker compose up -d`, then `python run.py`.

## How it works

- **Feed:** one websocket to `wss://data-stream.binance.vision/ws/btcusdt@trade`, one message per trade, reconnect with exponential backoff from 1 s to 30 s. A reconnect is a feed boundary: the sequence check starts fresh and it is not a missing-trades incident.
- **Detection:** `app/detectors.py`, stateful per symbol, no database access.
- **Storage:** Postgres 16. `trades` has its primary key on `(symbol, trade_id)`; on the live path `INSERT ... ON CONFLICT DO NOTHING RETURNING` decides whether a trade was a duplicate.
- **Alerting:** one alert per incident; a repeat of the same `dedupe_key` inside 120 s increments `suppressed` on the original; at most 6 sent alerts per rule per 5 minutes.
- **Scoring:** `app/injector.py` corrupts the recording and keeps the ground truth; `app/scoring.py` matches incidents to faults.
- **Stack:** Python 3.10+, FastAPI, uvicorn, Jinja2, websockets, psycopg 3. Server-rendered pages, hand-written SVG charts, no JavaScript, no build step. About 900 lines of Python.

## Documents

| File | What it is |
|---|---|
| `docs/REVIEW_GUIDE.md` | Start here. Review path, claims and evidence, challenge points, known weaknesses |
| `docs/SPEC.md` | What the app does: schema, rules, evidence model, alerting, scoring, screens |
| `docs/ARCHITECTURE.md` | Layout, module boundaries, conventions, startup flow, how it was checked |
| `docs/ACCEPTANCE.md` | The acceptance criteria, ticked only where verified, with the open items |
| `docs/decisions.md` | Numbered log of every choice where the build brief was silent or was departed from |
| `docs/BUILD_PLAN.md` | The order it was built in |
| `docs/DEMO_SCRIPT.md` | A 90-second walkthrough |
| `deploy/` | systemd units and a deploy script for a Lightsail box |

## Deploying

The project runs on a small Ubuntu server on port 8078, with only that port open. `deploy/deploy.sh <ip> <key.pem>` copies it over SSH, installs Docker and the virtualenv, and starts two systemd units (database, app). The firewall rule for 8078 is added in the Lightsail console. The database is bound to loopback and is not reachable from outside.

## Limitations

- One symbol, one venue (BTCUSDT on Binance). Multi-venue arbitration is not built.
- Thresholds are set by hand from a short sample. That justifies the starting numbers; it does not make them calibrated.
- The score comes from 12 injected faults. That demonstrates the method; it is not a statistically meaningful benchmark.
- The faults are synthetic (dropped, duplicated, reordered and resized trades on a real recording). Real outages are messier.
- Silence detection delay is bounded below by the 5 s threshold: you cannot notice a silence before it has lasted that long.
- A live run only reports the minutes it ran. A quiet half hour proves the detector was quiet, not that it is correct.
- "Alerts sent" means a row in `alerts` and a line in the process log. Nothing pages anyone outside the process.
- No authentication, no HTTPS, no retention or partitioning. One Postgres instance.
- The REST fallback URL is in `app/config.py` but not wired in.
- There is no committed automated test suite; see `docs/ARCHITECTURE.md` for what was checked and how.
