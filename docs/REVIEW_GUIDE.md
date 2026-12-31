# REVIEW GUIDE

For someone judging this project. It says what to look at, in what order, what you should see, and where it is weakest. It is deliberately not a sales page: the unflattering parts are listed in section 6.

## 1. What is being reviewed

A trade-feed watchdog for Binance BTCUSDT: six hand-written detection rules, an evidence-carrying incident store in Postgres, a fault injector that scores the detector against planted faults, and a dashboard. It was built to a written build brief; `docs/SPEC.md` describes what exists, `docs/decisions.md` lists every place the build departed from or filled a gap in the brief.

The claim worth testing is narrow: **the system can name what broke with proof, and it measures its own precision, recall and delay, including on data where nothing was planted.**

## 2. A ten-minute path

Use the live instance at <http://13.207.170.126:8078/> or run it locally (README). Expected results are in the right-hand column.

| Min | Do | You should see |
|---|---|---|
| 0-1 | Open `/` | Feed **connected**, live trade count rising on each 5 s refresh, last trade under a couple of seconds old |
| 1-2 | Read the score panel | Precision, recall, mean delay and faults injected (12), with a per-rule strip of caught/injected. Under precision, a second line: precision after human review |
| 2-3 | Read **Uninjected runs** | The clean replay: thousands of real trades, **0 incidents**. The live feed card beside it, with its own count |
| 3-5 | Open the injection run | Price path with dashed incident lines at event times; a trades-per-second graph below on the same axis (dips where trades were dropped, flat gaps for silences); a legend with counts |
| 5-7 | Read the incident table | Every row has detected time, event time, delay in ms, severity and the evidence as labelled fields. A MISSING_TRADES row names the exact id range and count |
| 7-8 | Scroll to **Per-fault results** | Each planted fault with its id window, whether its own rule caught it, delay, and every detection it produced (including the legitimate extra id-gap ones) |
| 8-9 | Under **Incidents**, press **Generate review token**, then reject one incident with the six characters the page shows and return to `/` | The token is shown once with its single-use, ten-minute expiry, and the row forms are prefilled with it. The same token a second time is refused. The status badge persists after reload; reviewed precision drops, precision against ground truth does not |
| 9-10 | Press **Inject and score** | A new run with new faults and a recomputed score. Do this a few times: it must never error |

## 3. Claims and where to verify them

| Claim | Where to check |
|---|---|
| Streams from the named host | `app/config.py` (`STREAM_URL`); `/health` shows `feed_connected`; the live card's trade count rises |
| All rules use exchange time | `app/detectors.py`; the only monotonic-clock use is the stale tick (`on_tick`) |
| MISSING_TRADES is exact | An incident's evidence: `missing_from`, `missing_to`, `count`, `last_good_trade_id` |
| Duplicates are absorbed by the database | `trades` primary key in `app/db.py`; `INSERT ... ON CONFLICT DO NOTHING RETURNING` in `Store.feed` |
| Alerts are deduplicated and rate-limited | `Store.emit` in `app/db.py`; the alert log shows `suppressed` rows and reasons |
| Delay is never negative and is in event time | `CHECK (delay_ms >= 0)` in the schema; `Incident.__post_init__` |
| Precision, recall and delay are computed, not typed | `app/scoring.py`, stored in `scores`, read by `/` |
| Why faults != detections | The note under the score tiles on a run page, with this run's counts; the per-fault table lists every detection beside its fault |
| The mean delay is not slow detection | The tile is labelled stale-weighted and shows the mean without STALE_FEED; per-rule delays are under the tiles |
| Review actions are gated | `POST /incidents/3/rejected` with no token returns 403; with a freshly minted token, 303; with the same token again, 409. A token minted for another run returns 404 |
| The clean run really is clean | Replay of the recording: 0 incidents; the number is on the dashboard |
| The score is honest about extra detections | A stale or reorder fault also leaves an id gap; the per-fault table lists it beside the fault |
| Indexes are used | See section 5 |
| No credential in the repo | `.env.example` holds local defaults only; `.env` is not copied by the deploy script |
| No JavaScript | `grep -c "<script" ` on any page returns 0 |

## 4. Where to look in the code (about 20 minutes)

In this order. Everything is under 230 lines.

1. `app/detectors.py` (145 lines): the six rules and every threshold. Pure: no I/O.
2. `app/db.py` (220): schema, ingest, alert cooldown and rate limit.
3. `app/injector.py` (100) and `app/scoring.py` (45): how faults are planted and how detections are matched back to them.
4. `app/feed.py` (81): websocket reader, reconnect, boundary.
5. `app/services.py` (125): seeding, replays, the live thread.
6. `app/web.py` (184) and `templates/`: routes and charts.

## 5. Ways to try to break it

- **Inject repeatedly.** The injector places 12 faults by retrying sub-seeds. 2,000 seeds all placed 12; if you find one that does not, that is a real bug.
- **Read the unexplained detections.** On some seeds a long missing-trades drop leaves a silence over 5 s and a STALE_FEED fires that no fault explains. It lowers precision on purpose. Check that the page says "unexplained" for it and does not hide it.
- **Check the quiet claim.** The clean replay is 0 incidents by construction of the thresholds. Ask whether that is evidence or tuning (see 6).
- **Query the database** (locally, `docker compose exec db psql -U watchdog`):
  - `SELECT code, count(*) FROM incidents GROUP BY 1;`
  - `EXPLAIN SELECT * FROM incidents WHERE code='MISSING_TRADES' ORDER BY detected_at DESC LIMIT 50;` uses `incidents_code_idx` once there is data (it will seq-scan 16 rows, correctly).
  - `INSERT` the same `(symbol, trade_id)` into `trades` twice: the second is a no-op.
- **Restart it.** `python run.py` twice: no error, no re-seed, incidents survive.
- **Cut the feed.** Block the websocket host: the dashboard shows "not connected" with the last error and the app keeps retrying with backoff; seeded runs still replay from the recording.

## 6. Known weaknesses

Stated so you do not have to find them.

- **The thresholds were set by hand on a short recording**, and the clean replay is the same recording they were set against. A 0-incident clean run therefore shows the thresholds are consistent with that sample; it does not show they generalise. The live run is the check on that, and its 7 incidents (all volume spikes just over the floor) show the floor sits near real large prints.
- **12 faults is a demonstration, not a benchmark.** Two of each kind; precision and recall are on a tiny sample.
- **The faults are synthetic.** They are corruptions of real trades, not real outages.
- **"Caught" is stricter than the brief's definition** (decisions #5). That lowers scores relative to the literal brief and is intentional, but it is a departure.
- **Only the live path uses the database to decide duplicates.** Replays use an in-memory set because the brief's `trades` table has no run id (decisions #4). The two paths raise the same incident but are different code.
- **No automated tests are committed.** The checks that were run are listed in `docs/ARCHITECTURE.md`; they were not kept.
- **The REST fallback is not implemented**, though it is named in the brief (decisions #17).
- **Authentication is minimal.** Accept and Reject need a token, but any visitor can mint one from the run page, which is the point of the demo: it limits one decision per token, it does not identify the reviewer or stop a visitor reviewing every row with enough clicks. **Inject and score does not need a token at all**, so anyone who can reach the dashboard can create runs. Tokens are sent over plain HTTP (no TLS), so anyone on the network path could read one.
- **The incident table is capped at 500 rows** so the brief's indexes are used (decisions #12).
- **Two precision figures on one tile** where the brief asked for a single number (decisions #15).
- **Each restart adds a live run**, so the run list grows (decisions #14).

## 7. Acceptance status

`docs/ACCEPTANCE.md` lists each criterion with `[x]` where it was verified by running the app and `[ ]` where it was not, with the reason. At the time of writing the open items are: replay with the network switched off, visual inspection of the charts, and a phone-width layout check.
