# Decisions log

Running notes on why things are the way they are. Newest at the bottom. One short entry per decision.

**How to use it:** add an entry whenever you pick a dependency, change the schema or a rule, or choose something where `SPEC.md` was silent. Don't rewrite old entries. If you change your mind, add a new entry that says so and mark the old one `(replaced by #N)`.

Format: `## N. Title` then a few lines: what, why, and anything it costs.

---

## 1. Postgres on host port 5433, not 5432
The brief's compose file publishes 5432. Another project's database already holds 127.0.0.1:5432 on this machine, so the watchdog's would not start. Moved to 5433 in `docker-compose.yml`, `.env.example` and the config default. Costs: anyone following the brief literally will see 5433 and need to know why. The container's internal port is unchanged.

## 2. Python 3.11, not the system 3.9
The brief asks for 3.10+. The system Python is 3.9.6, so the venv is built with Homebrew's 3.11. The code uses nothing newer than 3.10.

## 3. psycopg 3 as the Postgres driver
The brief's dependency list names FastAPI, uvicorn, Jinja2 and websockets but no database driver, and one is unavoidable. `psycopg[binary]` 3, synchronous, plain SQL. No connection pool package: web requests open a connection each (cheap on localhost) and each run has its own.

## 4. Trade deduplication: database is the authority live, memory elsewhere
The brief's `trades` table has no `run_id`, and its primary key is `(symbol, trade_id)`. Replaying the same recording in several runs through that table would mark every trade a duplicate on the second replay. So only the live path writes `trades` and takes the duplicate answer from `INSERT ... ON CONFLICT DO NOTHING RETURNING`. Replay runs (clean and injection) use an in-memory set of recent ids (20,000) in the detector for the same rule. Both paths raise the same incident.

## 5. "Caught" requires the fault's own rule
The brief says a fault is caught if any detection with a code in its expected set matches. A stale window and a reorder both also leave an id gap, so a missed STALE_FEED or OUT_OF_ORDER could hide behind MISSING_TRADES and still count. Changed to: caught only when a matching detection carries the fault's primary code. The id-gap detections still count as explained for precision and are listed in the per-fault table. Stricter than the brief, so scores can only be lower, never flattered.

## 6. Cooldown and rate limit run on exchange time
The cooldown (120 s) and rate limit (6 per rule per 5 min) compare `detected_at` (exchange clock), not wall time. A replay runs in a second and a wall-clock cooldown would never trigger; this way a replay and a live run behave identically.

## 7. A repeat inside the cooldown creates no new incident row
The brief says repeats are folded into the row instead of paging, and its first-run numbers (3 incidents, 3 alerts, 1 suppressed) imply the same. So a repeat increments `suppressed` on the original incident and writes an alert row with status `suppressed` pointing at it. Costs: the original row's `detected_at` is never the repeat's time; the alert log is where repeats are visible.

## 8. Rate-limited incidents are still stored
Past 6 sent alerts for a rule in 5 minutes the incident row is still created (it is real data and the report should show it); only its alert is written as `suppressed` with reason `rate limit`.

## 9. Severity map
Brief says high/medium/low but not which rule gets which. MISSING_TRADES, STALE_FEED and PRICE_SPIKE high; OUT_OF_ORDER and VOLUME_SPIKE medium; DUPLICATE_TRADE low (the second copy was absorbed, nothing changed). Changing it means a new entry here.

## 10. Spike rules wait for 50 trades and ignore late trades
Price and volume rules need a rolling median. They only fire once 50 trades are in the window, and only on in-order trades (an out-of-order trade is not a "current" price). The window clears at a feed boundary so a long disconnect cannot look like a price jump. The brief gives the window (200) but not the warm-up.

## 11. Injector placement: spacing and sub-seed retry
Brief says "spread across the stream" without a method. Faults are placed one after another after the first 120 trades, at least 45 clean trades apart, with the remaining slack drawn at random. The stale span depends on how busy the market was, which a greedy placement can misestimate. For about a third of seeds (684 of 2,000) that raised "recording too short" and the Inject button returned a 500. Fixed by retrying with derived sub-seeds (`seed:0`, `seed:1`, ...) up to 200 times; each seed is still deterministic. 0 of 2,000 seeds fail now. Costs: a seed's result depends on the retry that fit, not only on the seed.

## 12. The run report caps the incident table at 500 rows
Criterion 4 wants the incident page to use the brief's two indexes. The brief has no `run_id` index, so an uncapped `WHERE run_id = ? ORDER BY event_time` seq-scans once there is data. With `LIMIT 501` the planner walks `incidents_event_time_idx`; checked with `EXPLAIN` on 100,000 synthetic rows, as was the per-code query on `incidents_code_idx`. Counts on the page come from a separate grouped query, and a note shows when the table is truncated. No `(run_id, event_time)` index was added, because the brief lists the indexes.

## 13. Extra columns on `runs`: `series`, `meta`, `flow`
The price path needs a price series for replay runs, which do not write `trades` (see #4). Rather than add a table, `runs.series` holds a downsampled `[ts_ms, price]` list (at most about 1,200 points; every second point is dropped and the stride doubles when it grows). `runs.flow` holds trades per time bucket the same way. `runs.meta` holds the seed and source. The scoring ground truth sits in `scores.cases`, so a score can be re-read without re-injecting.

## 14. One live run per process start
Each `python run.py` creates a new `live` run. Old ones stay and show in the run list. Simple and honest (each run is one contiguous stretch of feed), but the list grows with restarts. No pruning (out of scope).

## 15. Two precision figures on the dashboard
Brief says precision is computed from the injection run and also that rejections reduce the figure shown. The tile shows precision against ground truth as the headline and, beneath it, reviewed precision `(incidents - rejected) / incidents` with the rejected count. Only the second moves when a person rejects. Costs: two numbers where the brief says "four numbers, no decoration".

## 16. Binds 0.0.0.0
The brief's deployment steps curl the app from outside the box, which needs a non-loopback bind. Review actions are token-gated (#25) but the rest of the dashboard is not, so keep it behind the firewall. If you run it on a laptop on shared Wi-Fi, anyone on the network can press Inject or reject incidents.

## 17. The REST fallback is not wired in
The brief names `https://data-api.binance.vision/api/v3/trades?symbol=BTCUSDT&limit=1000` as a fallback but its list of what gets built has no fallback behaviour. The URL is in `app/config.py`; nothing calls it. If the websocket is blocked the live run shows "not connected" and keeps retrying with backoff. Wiring it would mean polling and deduping against ids; a new entry first.

## 18. Review controls are plain POST links with no body
`POST /incidents/{id}/{accepted|rejected|open}` carries everything in the path, so no form parsing (and no `python-multipart` dependency) is needed. Redirect (303) back to the run, anchored on the row.

## 19. Recording: 95 seconds, temp file then rename
Brief says at least 90 seconds. 95 s gave 2,981 trades on the day (the first sample had 1,786 in 90 s; the market was busier). The recording is written to `*.tmp` and renamed only when complete, so an interrupted first run cannot leave a truncated file that every later run would trust.

## 20. The stale tick uses a monotonic clock, and fires once per silence
The brief says every rule uses trade time, but the live tick necessarily measures real silence. It uses `time.monotonic()` (immune to clock changes) and sets a flag so the next trade does not raise a second STALE_FEED for the same silence. Event time of that incident is the last trade's `T`; detected time is that plus the measured silence.

## 21. Trade-flow graphs (added after the first build)
Not in the brief. Trades per second as bars: a rolling 5-minute graph on the dashboard (held in memory, not stored) and one per run on the same time axis as the price path with the same incident markers (`runs.flow`, see #13). Reason: a missing run shows as a dip and a stale window as a flat gap, which makes the detectors' inputs visible. Existing runs were backfilled from the recording and, for one live run, the `trades` table.

## 22. Dark high-contrast theme (added after the first build)
A permanent dark palette modelled on GitHub's Dark High Contrast, in CSS variables in `templates/base.html`; the six rule colours were brightened for black. It no longer follows the system colour scheme.

## 23. "Alerts sent" means a row and a log line
There is no notification channel (and the brief allows none that costs money). A sent alert is a row in `alerts` and a line printed by the process. Don't describe it as paging anyone.

## 24. No committed test suite
Verification was by running the app and one-off scripts that were not kept (listed in `docs/ARCHITECTURE.md`). A `tests/` directory covering the cooldown, rate limit, boundary and injector placement is the obvious next step; not built.

## 25. Review actions are gated by one shared token (superseded by #32)
Accept and Reject were open to anyone who could reach the port. They now require `REVIEW_TOKEN` from `.env`, as an `X-Review-Token` header or an HttpOnly, SameSite=Strict cookie set by an Unlock form on the run page (form posts are parsed with the standard library, so no multipart dependency). The cookie holds an HMAC of the token, not the token. If the token is blank, `run.py` generates one into `.env` (mode 600, never printed) so a first run needs no manual step and nothing secret is committed; with no token at all, review is disabled rather than open. Costs: it is a shared password, sent in clear over HTTP, with no per-user identity or audit of who reviewed.

## 26. `/inject` is not gated
Only the review actions were asked to be gated. Inject and score creates a run and rewrites the headline score, so on a public server anyone can still do that. Extending the same token check to it is one line in `app/web.py`; it would also stop a reviewer pressing the button without the token. Not done without a decision.

## 27. `reseed.py` prints a plan, needs `--confirm`, and clears four tables
Reviews are the `status` column on incidents, so clearing incidents clears them. Without `--confirm` it prints the target database (password masked), how many runs, incidents (with accepted and rejected counts), alerts and scores it would delete, what it keeps (schema, `trades` row count, recording, live log), and exits 2 having deleted nothing. With `--confirm` it runs `TRUNCATE incidents, alerts, scores, runs RESTART IDENTITY` with the tables listed explicitly and no `CASCADE`, so a table it does not know about cannot be hit; ids restart at 1. The `trades` table and the recording are kept. It then re-seeds the clean replay and the seed-7 injection run so the dashboard has a baseline score. It refuses to delete while the app listens on its port, because the live thread holds a run row it would delete, and nothing calls it on startup. Cost: the earlier live runs and every earlier review are gone from the database. The baseline run's 16 alerts remain in the alert log.

## 28. Score explanation and delay labelling
Twelve faults give sixteen detections because a stale window and a reordered trade each also leave an id gap (decisions #5 keeps them out of the "caught" test but counts them as explained). The run page now states this with the run's own counts. Mean delay is labelled stale-weighted and shown with the mean without STALE_FEED and per-rule delays, because STALE_FEED's delay is the silence itself and otherwise reads as slow detection.

## 29. Seed 7 now produces a different run
The sub-seed retry (#11) seeds the generator from `"seed:k"` instead of `seed`, so seed 7 places its faults differently from before the fix: 1,856 trades, mean delay 2,600 ms, median 68 ms, instead of 2,413, 2,094 ms and 0 ms. Quoted numbers in the docs were updated. Any score written down before that change will not reproduce.

## 30. Retention by host cron, not pg_cron and not the app
The live feed grows the `trades` table and the live log by about 0.5 GB a day, with no retention in the brief. `deploy/trim.sh` deletes `trades` older than 3 days (a number argument, at least 1) and cuts the live log to its last 200,000 lines, run from the host's cron every 30 minutes. Chosen over pg_cron because the stock `postgres:16` image lacks the extension (a custom image, preload settings and a restart), pg_cron cannot touch a file on disk, and any extension step in the app's schema would break a clean `docker compose up`. The log is trimmed with copy-tail, empty, append, because the app holds the file open in append mode; lines written in the instant between the copy and the empty can be lost and the order of lines near the cut is not guaranteed. The script is not called by the app, `run.py` or deploy, and not installed until the cron line is run on the server. Cost: a host-level setting outside the repo's one-command start, and a three-day horizon on duplicate detection for the live path.

## 31. Deploys by GitHub Actions, using the existing script
The deploy was a manual script from a laptop. The workflow runs that same `deploy/deploy.sh` from a runner, so there is one deploy path, not two. Pull requests get checks only; a push to `main` that changes more than docs runs checks, deploys, then curls `/health` from outside; a manual run takes a `ref` input and is the rollback. It authenticates with a dedicated ed25519 deploy key stored as the secret `DEPLOY_SSH_KEY` (not the Lightsail default key, so it can be revoked alone) and pins the server's host key in `DEPLOY_KNOWN_HOSTS`. Deploys are serialized and never cancelled half way, and the `production` environment can require a reviewer. `deploy.sh` was changed to exit 1 when the app never becomes healthy, because it used to exit 0 and a CI run would have shown green over a dead app. Costs: the deploy key is a long-lived credential in GitHub with shell access to the server as `ubuntu`; every code push restarts the live feed and starts a new live run; the repository is public, so the workflow file and the server IP in the README are visible. SSH (port 22) must stay reachable from GitHub's runners, which have no fixed addresses.

## 32. Review actions take a single-use token, minted on the page
Accept and Reject sat behind one shared `REVIEW_TOKEN`, generated into `.env` and never printed, so a visitor who opened the link could not act at all, which is the opposite of what a demo is for. Review is now a token the visitor mints: `POST /review/token` returns six characters from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789` (0/O and 1/I removed, since the token is read off one screen and typed on another), stores only the SHA-256 in `review_tokens` with the run it belongs to and a ten-minute expiry, and the run page prints the plaintext once. A token is spent by one Accept or Reject on that run: the claim and the status change run in one `with c.transaction()` with the token row locked `FOR UPDATE`, so a double post cannot both win (the second gets 409); a token from another run gets 404 and is not spent. Minting is capped at ten a minute per IP in process memory. The env var, the unlock form, the review cookie and `ensure_review_token()` in `run.py` are gone; `reseed.py` truncates `review_tokens` too, because it references `runs` and the explicit `TRUNCATE` list would otherwise fail. The reviewed-precision figure is untouched: a rejection still pulls it below the claimed figure. Costs: the plaintext rides in the redirect query string, so it lands in the browser's history and the access log for that one request; 32^6 is about 1.07e9, short for a password and enough for a ten-minute single-use gate; the IP cap is per process, so a restart clears it; and since only the hash is stored, a lost token cannot be recovered, only re-minted. `open` (un-review) is still accepted by the route and also spends a token; nothing in the UI offers it.
