# ACCEPTANCE

The build is done when **all** of these hold, checked by running the app (not by reading the code). `[x]` means verified by running it. `[ ]` means not yet verified; the note says why.

## Runtime
- [x] `docker compose up -d && python run.py` comes up clean on an empty database volume: no manual SQL, no edited code, no pre-created database. *(Verified after `docker compose down -v`, and again on a fresh Ubuntu 24.04 server deployed with `deploy/deploy.sh`. It also needs the venv and `pip install -r requirements.txt` first.)*
- [x] The schema applies on first start and again on the second start without error, and a restart loses no incidents (16 before, 16 after).
- [x] `GET /health` returns `{"ok": true, ...}` with the feed state.
- [x] No credential is committed: the database URL comes from `.env`; `.env.example` holds only the local defaults.

## Feed
- [x] The feed connects to `wss://data-stream.binance.vision/ws/btcusdt@trade`, and the dashboard shows a rising trade count and the age of the last trade.
- [x] A recording exists at `data/stream_btcusdt.jsonl` (2,981 trades).
- [ ] The recording replays with **no network at all**. *(The replay path reads only the file and the local database; it has not yet been run with the network switched off.)*

## Storage
- [x] `trades` has its primary key on `(symbol, trade_id)`; inserting the same trade twice leaves one row and records a DUPLICATE_TRADE incident.
- [x] Indexes exist on `incidents(event_time)` and `incidents(code, detected_at DESC)`, and `EXPLAIN` shows index scans for the run report query and the per-code query on 100,000 rows. *(Only with the 500-row cap; an uncapped per-run query seq-scans. See decisions #12. On the 16-row demo data the planner correctly prefers a seq scan.)*
- [x] Alerts are deduplicated: the same fault inside the cooldown gives one alert and an incremented `suppressed`; the seventh alert for a rule inside 5 minutes is written as suppressed.

## Detection and scoring
- [x] Each of the six rules fires at least once in the injection run, and the per-rule table shows caught equals injected (2 of 2 each).
- [x] Every incident row shows its evidence, event time, detection time and a delay in milliseconds.
- [x] Precision, recall and mean delay appear on the dashboard, computed from the last injection run, not typed in.
- [x] The uninjected runs appear separately with their own incident counts: clean replay 0; live 7, each explained as a genuine large print over the floor.
- [x] The clean replay of the recording raises 0 incidents.
- [x] **Inject and score** works for any seed (2,000 seeds placed 12 faults; five live presses returned a redirect, not an error).

## Review and charts
- [x] A person can mark an incident accepted or rejected from the report, the state persists, and the reviewed precision on the dashboard changes (100% to 93.8% after one rejection of 16).
- [ ] The price chart marks every incident at its **event** time, not its detection time. *(Positions are computed from `event_time` in `app/web.py` and the pages render; the rendered chart has not been inspected in a browser.)*
- [ ] The trade-flow graphs read correctly (a dip for a missing run, a gap for a stale window). *(Data and SVG are produced; not visually inspected.)*
- [ ] Every page is readable at 390 px wide with no horizontal page scroll. *(Layout has a mobile breakpoint and scrolling tables; not checked on a phone-sized viewport.)*
- [x] No `<script>` element exists in any rendered page.

## Integrity and claims
- [x] Nothing in the code reads or references any employer codebase, credential or internal system name.
- [x] No page, README or caption claims anything about models, training, prediction, or production readiness.
- [x] The unflattering numbers are on the page: the unexplained STALE_FEED on another seed lowered precision to 94.1% and was shown, not hidden.

## Deployment (not part of the automated checks)
- [x] Runs on the Lightsail box on port 8078; `/health` answers from outside; 5432 and 5433 are not reachable from outside; the dashboard shows the live feed connected and the trade count rising.
