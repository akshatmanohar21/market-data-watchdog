# BUILD PLAN

The order this was built in, and the order any rebuild should follow. Each phase ends with the check named in it; do not start the next phase until it passes. Rules are in `docs/SPEC.md`; layout in `docs/ARCHITECTURE.md`.

## Phase 0: Scaffold
- [x] Python 3.11 venv, `requirements.txt` (fastapi, uvicorn, jinja2, websockets, psycopg[binary])
- [x] `.env.example` with the three settings; `app/config.py` reads `.env` with working defaults
- [x] Directory layout from ARCHITECTURE.md

## Phase 1: Feed reader (first, and confirm it streams)
- [x] `app/feed.py`: connect, normalise, reconnect with backoff 1 s to 30 s, `BOUNDARY` after a drop
- [x] **Confirm it streams from `data-stream.binance.vision`** before anything else: 240 real trades in 10 s, ids strictly +1
- [x] Record 95 s to `data/stream_btcusdt.jsonl` (temp file, then rename)

## Phase 2: Detectors
- [x] `app/detectors.py` with the six rules and the thresholds in SPEC section 4
- [x] Check: replaying the recording through it gives **0 incidents**

## Phase 3: Storage and the evidence model
- [x] `docker-compose.yml`: postgres:16, loopback only, named volume, healthcheck
- [x] `app/db.py`: schema (idempotent), `wait_for_db`, `Store`
- [x] Trade dedupe through `ON CONFLICT DO NOTHING RETURNING`
- [x] Alert cooldown (120 s) and rate limit (6 per rule per 5 min)
- [x] Check: duplicate insert leaves one row and one DUPLICATE_TRADE incident; repeat inside cooldown increments `suppressed`

## Phase 4: Fault injector and scoring
- [x] `app/injector.py`: 12 faults, two of each, deterministic per seed, ground truth kept
- [x] `app/scoring.py`: precision, recall, delay, per-rule table
- [x] Check: every rule fires and per-rule caught equals injected; injection places 12 faults for 2,000 seeds

## Phase 5: Dashboard and report
- [x] `templates/` with a dark high-contrast theme, no `<script>` anywhere
- [x] `GET /`: status, live trade flow, score, uninjected runs, alert log, Inject and score
- [x] `GET /runs/{id}`: price path with incidents at event time, trade flow, legend, incident table with accept/reject, per-fault table
- [x] Check: rejecting an incident changes the reviewed precision and the state persists across reload

## Phase 6: Seeding and the one command
- [x] `run.py`: wait, schema, recording, seed (only when empty), live feed, serve
- [x] Check: wiped volume then `python run.py` comes up clean; second start does not re-seed or lose incidents

## Phase 7: The live run, nothing injected
- [x] Left running for 11 minutes: 24,564 trades, 7 incidents, each explained (SPEC section 8)

## Phase 8: Documents
- [x] README, review guide and everything under `docs/`, written last from the running code

## Phase 9: Final verification
- [ ] Walk every item in `docs/ACCEPTANCE.md`; the unchecked ones there are the open items
- [x] Deployed to a Lightsail box on port 8078; `/health` answers from outside, 5432 and 5433 are not reachable

## Added after the first build
- [x] Trade-flow graphs (dashboard rolling window and per-run), `runs.flow` column
- [x] Dark high-contrast theme
- [x] Fix: `/inject` returned 500 for about a third of seeds; placement now retries sub-seeds

- [x] Run page explains why faults and detections differ; mean delay labelled stale-weighted with the per-rule breakdown
- [x] Shared review token on Accept/Reject; `reseed.py` to clear runs for a clean recording

## Ongoing
- [ ] Any dependency, schema, rule, threshold or spec deviation has an entry in `docs/decisions.md`
