import asyncio
import json
import os
import time
from dataclasses import asdict

from . import config, db, feed
from .injector import inject
from .scoring import score
from psycopg.types.json import Jsonb


def ensure_recording(log=print):
    if config.RECORDING.exists() and config.RECORDING.stat().st_size > 0:
        return
    config.DATA_DIR.mkdir(exist_ok=True)
    log(f"no recording at {config.RECORDING}; recording 95s from {config.STREAM_URL} ...")
    tmp = str(config.RECORDING) + ".tmp"
    n = asyncio.run(feed.record(tmp, seconds=95))
    os.replace(tmp, config.RECORDING)
    log(f"recorded {n} trades")


def replay(mode, trades, meta=None):
    run_id = db.create_run(mode, config.SYMBOL, meta)
    s = db.Store(run_id, config.SYMBOL, store_trades=False)
    try:
        for t in trades:
            s.feed(t)
        s.save(finished=True)
    finally:
        s.close()
    return run_id


def clean_replay():
    return replay("replay_clean", feed.read_jsonl(config.RECORDING), {"source": config.RECORDING.name})


def injection_run(seed):
    trades = feed.read_jsonl(config.RECORDING)
    corrupted, cases = inject(trades, seed)
    run_id = replay("injection", corrupted, {"seed": seed, "source": config.RECORDING.name})
    with db.connect() as c:
        rows = c.execute("SELECT id, code, dedupe_key, delay_ms FROM incidents WHERE run_id=%s", (run_id,)).fetchall()
        sc = score(rows, cases)
        c.execute(
            "INSERT INTO scores (run_id, faults, detections, explained, precision, recall, mean_delay_ms, "
            "median_delay_ms, per_rule, cases) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (run_id, sc["faults"], sc["detections"], sc["explained"], sc["precision"], sc["recall"],
             sc["mean_delay_ms"], sc["median_delay_ms"], Jsonb(sc["per_rule"]), Jsonb(sc["cases"])))
    return run_id


def seed_if_empty(log=print):
    with db.connect() as c:
        empty = c.execute("SELECT count(*) AS n FROM runs WHERE mode IN ('replay_clean','injection')").fetchone()["n"] == 0
    if empty:
        log("seeding: clean replay + injection run")
        clean_replay()
        injection_run(seed=7)


# ---------------- live ----------------
LIVE = {"run_id": None, "connected": False, "trades": 0, "last_trade_ts": None, "last_recv": None,
        "disconnects": 0, "last_error": None, "started": time.time(), "flow": {}}


async def _live_main():
    run_id = db.create_run("live", config.SYMBOL, {"stream": config.STREAM_URL})
    LIVE["run_id"] = run_id
    s = db.Store(run_id, config.SYMBOL, store_trades=True)
    log = open(config.LIVE_LOG, "a")

    def on_disc(msg):
        LIVE["connected"] = False
        if msg != "closed":
            LIVE["last_error"] = msg
        LIVE["disconnects"] += 1 if msg == "closed" else 0

    async def ticker():
        k = 0
        while True:
            await asyncio.sleep(1)
            s.tick(time.monotonic())
            k += 1
            if k % 5 == 0:
                s.save()

    tk = asyncio.create_task(ticker())
    try:
        async for t in feed.stream(on_disconnect=on_disc):
            if t is feed.BOUNDARY:
                s.boundary()
                continue
            LIVE["connected"] = True
            now = time.monotonic()
            log.write(json.dumps(asdict(t)) + "\n")
            s.feed(t, now)
            sec = t.ts // 1000
            LIVE["flow"][sec] = LIVE["flow"].get(sec, 0) + 1
            if s.n % 100 == 0:
                for old in [k for k in list(LIVE["flow"]) if k < sec - 400]:
                    LIVE["flow"].pop(old, None)
            LIVE.update(trades=s.n, last_trade_ts=t.ts, last_recv=time.time())
            if s.n % 50 == 0:
                log.flush()
    finally:
        tk.cancel()
        s.save(finished=True)
        s.close()


def start_live():
    import threading

    def run():
        while True:
            try:
                asyncio.run(_live_main())
            except Exception as e:  # noqa: BLE001
                LIVE["last_error"] = repr(e)
                time.sleep(5)

    threading.Thread(target=run, daemon=True, name="live-feed").start()
