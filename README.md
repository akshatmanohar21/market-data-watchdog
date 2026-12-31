# Market data watchdog: "Did the feed break, and can you prove it?"

A feed handler that does not trust its feed. It checks every Binance BTCUSDT trade against the one before it, names what broke with the evidence that proves it, and scores itself against faults it planted on purpose. Detection is six hand-written rules. There is no model, no training and no prediction in it.

The thing to judge is not the detection. It is the **measurement**: precision, recall and detection delay from planted faults, shown next to a run with nothing injected, so the false positives are on the record too.

**For a reviewer:** start with [`docs/REVIEW_GUIDE.md`](docs/REVIEW_GUIDE.md). It has a ten-minute path through the running app, a table of every claim with where to verify it, the places most worth challenging, and a list of the known weaknesses.

## Live instance

<http://13.207.170.126:8078/> (health check: `/health`)

It runs the same code as this repository on a small cloud server, with the live Binance feed attached. Reading is open. **Accept and Reject need a single-use review token, minted on the run page** (see "Reviewing incidents"). **Inject and score is not gated**, so anything done with it is visible to the next person until the demo is reset.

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

## How to read the score

**Precision: twelve faults can give sixteen detections.** A fault can legitimately own more than one detection. A stale window leaves an id gap behind it, and a trade that is held back out of order leaves a one-id gap where it should have been. Each of those is reported by its own rule (STALE_FEED, OUT_OF_ORDER) **and** by MISSING_TRADES for the gap. Both count as explained. In the seeded run that is 12 detections by each fault's own rule plus 4 secondary ones (2 from stale, 2 from reorder) = 16, with 16 of 16 explained. Only a detection that no fault accounts for lowers precision, and when one appears it is shown as "unexplained" in the incident table. The run page prints this rule, with the counts for that run, next to the precision figure.

**Mean delay is stale-weighted.** The mean is far above the median because STALE_FEED can only fire after the feed has already been quiet for 5 s, so its delay is the silence itself, not slow detection. The score tile is labelled "stale-weighted", shows the mean without STALE_FEED beside it, and the per-rule delays sit under the tiles. In the seeded run: mean 2,600 ms, median 68 ms, mean without STALE_FEED 806 ms, STALE_FEED mean 11,568 ms.

## Reviewing incidents

Accept and Reject need a **single-use review token**, minted from the page. Press **Generate review token** above the incident table and the run page shows six characters once, from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789` (no 0/O, no 1/I, so it survives being read off a screen and typed on a phone). The token belongs to that run, works for one Accept or Reject, expires after ten minutes, and only its SHA-256 is stored, so it cannot be shown again: mint another for the next decision. After minting, every row's token field is prefilled, so a visitor's path is one button and then one button.

A `POST` with no token returns 403, a spent token returns 409, and a token minted for another run returns 404 without being spent. Minting is capped at ten a minute per IP. There is no review password to set or read on the server: `.env` holds no review secret, and there is no cookie to unlock.

The token travels over plain HTTP, so on the public server treat it as disposable rather than as security. See Limitations.

## Clearing the demo for a clean recording

`reseed.py` is run by hand and nothing calls it on startup. First look at what it would do (this deletes nothing, and works while the app is running):

```
python reseed.py
```

It prints the target database, how many runs, incidents (with accepted and rejected review decisions), alerts and scores it would delete, and what it keeps. To delete, stop the app and add the confirm flag:

```
python reseed.py --confirm
```

It deletes every run, incident (and so every review decision), alert and score, and restarts their numbering at 1. It never drops a table or index, never touches the `trades` table, the recording or the live log, and uses an explicit table list with no `CASCADE`. It then re-seeds the clean replay and one injection run (seed 7) as the baseline. It refuses to delete while the app is listening on its port.

On the server, from your machine (the app is always started again, even if the reseed refuses or fails):

```
ssh -i ~/.ssh/lightsail-mumbai.pem ubuntu@<ip> 'sudo systemctl stop watchdog-app; cd ~/market-data-watchdog && .venv/bin/python reseed.py --confirm; sudo systemctl start watchdog-app'
```

Afterwards the dashboard shows: the seed-7 score (precision 100%, 16 of 16 explained, recall 100%, 12 faults, mean delay 2,600 ms, median 68 ms, 806 ms without STALE_FEED); a clean replay #1 with 2,981 trades and 0 incidents; a new live run #3 starting at 0 incidents; and an alert log holding only the baseline run's 16 alerts.

## Results at build time (29 Dec 2026)

| Run | Trades | Incidents |
|---|---|---|
| Clean replay of the recording | 2,981 | 0 |
| Injection run, seed 7 | 1,856 | 16 detections from 12 faults, all 12 caught (precision 100%, mean delay 2,600 ms, median 68 ms, 806 ms without STALE_FEED) |
| Live feed, nothing injected, 11 minutes | 24,564 | 7, all VOLUME_SPIKE: genuine prints of $105k-$122k just over the floor (recorded on a local run before the database was cleared for a fresh recording; it is not in the database now) |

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

## Automated deploys (GitHub Actions)

`.github/workflows/deploy.yml` runs the same `deploy/deploy.sh` from a GitHub runner:

| Event | What runs |
|---|---|
| Pull request | checks only: the code compiles and imports, the scripts parse, no secret or `.env` is tracked |
| Push to `main` that changes code (docs-only pushes are ignored) | the same checks, then a deploy, then a `/health` check from outside |
| Manual run from the Actions tab (**Run workflow**) | deploys any commit, tag or branch you type in: this is the rollback |

One-time setup. Use a **dedicated deploy key**, not your Lightsail default key, so it can be revoked on its own:

```
ssh-keygen -t ed25519 -f ~/.ssh/watchdog-deploy -N "" -C "github-actions-deploy"
cat ~/.ssh/watchdog-deploy.pub | ssh -i ~/.ssh/lightsail-mumbai.pem ubuntu@<ip> 'cat >> ~/.ssh/authorized_keys'
gh secret set DEPLOY_HOST < <(printf '%s' '<ip>')
gh secret set DEPLOY_SSH_KEY < ~/.ssh/watchdog-deploy
ssh-keyscan -t ed25519 <ip> 2>/dev/null | gh secret set DEPLOY_KNOWN_HOSTS
```

The third secret pins the server's host key, so a swapped server is refused instead of trusted. Optional: in the repository's **Settings, Environments, production**, add yourself as a required reviewer so every deploy waits for your approval. Check a run with `gh run watch`, trigger one with `gh workflow run deploy.yml -f ref=main`. To revoke access, delete the `github-actions-deploy` line from `~/.ssh/authorized_keys` on the server.

What it does not do: it does not clear data (`reseed.py`), install the trim schedule, change the Lightsail firewall or touch the server's `.env`. A deploy restarts the app, which starts a new live run. Only pushes to `main` can deploy, and pull requests from forks never receive the secrets.

## Keeping disk use bounded

The live feed adds roughly 26 trades per second on average (about 0.5 GB a day between the `trades` table and the live log file, more on busy days). `deploy/trim.sh` deletes `trades` rows older than 3 days and cuts `data/live_btcusdt.jsonl` to its last 200,000 lines. It touches nothing else (not runs, incidents, alerts, scores, the schema or the recording) and rejects unsafe arguments (days below 1). The app never calls it.

Try it by hand on the server, then schedule it every 30 minutes from the host's cron (not from the app):

```
cd ~/market-data-watchdog && deploy/trim.sh          # or: deploy/trim.sh <days> <keep_lines>
( crontab -l 2>/dev/null | grep -v 'deploy/trim.sh'; echo '*/30 * * * * /home/ubuntu/market-data-watchdog/deploy/trim.sh >> /home/ubuntu/market-data-watchdog/data/trim.log 2>&1' ) | crontab -
```

Remove the schedule: `crontab -l | grep -v 'deploy/trim.sh' | crontab -`. Check it ran: `tail -3 ~/market-data-watchdog/data/trim.log`. Nothing in the app reads old `trades` rows (price paths and flow graphs come from `runs.series` and `runs.flow`), so the only thing lost past the cutoff is catching a duplicate of a trade older than the cutoff. `deploy/deploy.sh` copies the script but does not install the schedule.

## Limitations

- One symbol, one venue (BTCUSDT on Binance). Multi-venue arbitration is not built.
- Thresholds are set by hand from a short sample. That justifies the starting numbers; it does not make them calibrated.
- The score comes from 12 injected faults. That demonstrates the method; it is not a statistically meaningful benchmark.
- The faults are synthetic (dropped, duplicated, reordered and resized trades on a real recording). Real outages are messier.
- Silence detection delay is bounded below by the 5 s threshold: you cannot notice a silence before it has lasted that long.
- A live run only reports the minutes it ran. A quiet half hour proves the detector was quiet, not that it is correct.
- "Alerts sent" means a row in `alerts` and a line in the process log. Nothing pages anyone outside the process.
- Only the review actions are gated, and anyone who can reach the page can mint a token, which is the point of the demo: the gate limits a visitor to one decision at a time, it does not identify who took it. The dashboard is otherwise open, **Inject and score is not gated**, and there is no HTTPS, so a token is sent in clear. A minted token is in the redirect's query string for that one request, so it also lands in the browser history and the access log. No retention for `runs`, `incidents` or `alerts`, and no partitioning (the `trades` table and live log are trimmed by the optional `deploy/trim.sh`). One Postgres instance.
- The REST fallback URL is in `app/config.py` but not wired in.
- There is no committed automated test suite; see `docs/ARCHITECTURE.md` for what was checked and how.
