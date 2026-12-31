import hashlib
import secrets
import time
from collections import Counter
from datetime import datetime, timezone
from statistics import mean
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from . import config, db, services
from .detectors import CODES
from .scoring import matches

app = FastAPI(title="Market data watchdog")
templates = Jinja2Templates(directory=str(config.ROOT / "templates"))

PAGE_LIMIT = 500
COLORS = {"MISSING_TRADES": "#ff7b72", "STALE_FEED": "#f0b72f", "OUT_OF_ORDER": "#39c5cf",
          "DUPLICATE_TRADE": "#d2a8ff", "PRICE_SPIKE": "#71b7ff", "VOLUME_SPIKE": "#26cd4d"}


def fmt_ts(dt):
    return dt.strftime("%H:%M:%S.") + f"{dt.microsecond // 1000:03d}" if isinstance(dt, datetime) else "-"


def fmt_dt(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S") if isinstance(dt, datetime) else "-"


def fmt_ev(ev):
    return ", ".join(f"{k}={v}" for k, v in ev.items())


def fmt_chips(ev):
    from markupsafe import Markup, escape
    return Markup("".join(f'<span class="kv"><i>{escape(k)}</i>{escape(v)}</span>' for k, v in ev.items()))


templates.env.filters.update(ts=fmt_ts, dt=fmt_dt, ev=fmt_ev, chips=fmt_chips)
templates.env.globals.update(COLORS=COLORS)


def reviewed(n, rejected):
    return (n - rejected) / n if n else None


def bars(buckets, width_s, t0_ms, t1_ms, W, H, L, R, T, B):
    """Trades-per-second bars as one SVG path. buckets: [(start_sec, count)]."""
    if not buckets:
        return None
    rates = [(b, n / width_s) for b, n in buckets]
    top = max(r for _, r in rates) or 1
    span = max(1, t1_ms - t0_ms)
    X = lambda ms: L + (ms - t0_ms) / span * (W - L - R)
    d = []
    for b, r in rates:
        x0, x1 = X(b * 1000), X((b + width_s) * 1000)
        if x1 < L or x0 > W - R:
            continue
        x0, x1 = max(x0, L), min(x1, W - R)
        y = T + (1 - r / top) * (H - T - B)
        d.append(f"M{x0:.1f},{H - B:.1f}V{y:.1f}H{max(x1, x0 + 0.6):.1f}V{H - B:.1f}Z")
    yt = [{"y": round(T + (1 - k / 2) * (H - T - B), 1), "label": f"{top * k / 2:.0f}"} for k in range(3)]
    return {"d": "".join(d), "yt": yt, "top": top}


TOKEN_LEN = 6
# No 0/O and no 1/I: a token is read off one screen and typed on another.
TOKEN_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
TOKEN_TTL_S = 10 * 60
MINT_LIMIT, MINT_WINDOW_S = 10, 60
_mints = {}   # client ip -> [monotonic mint times]. Process memory: one uvicorn worker, cleared on restart.


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def shown_token(value):
    """The token handed back to the run page after minting. Only a well-formed one is ever put on the page."""
    v = (value or "").strip().upper()
    return v if len(v) == TOKEN_LEN and all(ch in TOKEN_ALPHABET for ch in v) else None


def may_mint(ip):
    """Ten mints a minute per IP, counted in this process (see _mints)."""
    now = time.monotonic()
    if len(_mints) > 2000:  # forget addresses that have gone quiet, so the dict cannot grow without bound
        for k in [k for k, v in _mints.items() if not v or v[-1] <= now - MINT_WINDOW_S]:
            _mints.pop(k, None)
    hits = [t for t in _mints.get(ip, []) if t > now - MINT_WINDOW_S]
    if len(hits) >= MINT_LIMIT:
        _mints[ip] = hits
        return False
    hits.append(now)
    _mints[ip] = hits
    return True


def delay_breakdown(score):
    """The mean is dominated by STALE_FEED, whose delay is the silence itself. Show it with and without."""
    cases = score["cases"]
    non = [c["delay_ms"] for c in cases if c["caught"] and c["kind"] != "stale"]
    st = [c["delay_ms"] for c in cases if c["caught"] and c["kind"] == "stale"]
    return {"mean": score["mean_delay_ms"], "median": score["median_delay_ms"],
            "no_stale": mean(non) if non else 0, "stale": mean(st) if st else None, "stale_n": len(st)}


def precision_note(score):
    """Why N faults produce more than N detections, with the counts for this run."""
    extra = Counter()
    for c in score["cases"]:
        extra[c["kind"]] += sum(1 for d in c["detections"] if d["code"] != c["primary"])
    return {"secondary": sum(extra.values()), "by_kind": {k: v for k, v in extra.items() if v},
            "unexplained": score["detections"] - score["explained"]}


@app.get("/health")
def health():
    L = services.LIVE
    with db.connect() as c:
        c.execute("SELECT 1")
    return {"ok": True, "db": True, "feed_connected": L["connected"], "live_trades": L["trades"]}


@app.get("/")
def dashboard(request: Request):
    L = services.LIVE
    age = round(time.time() - L["last_recv"], 1) if L["last_recv"] else None
    with db.connect() as c:
        inj = c.execute("SELECT s.*, r.meta, r.id AS rid FROM scores s JOIN runs r ON r.id=s.run_id "
                        "ORDER BY s.id DESC LIMIT 1").fetchone()
        inj_rev = None
        if inj:
            r = c.execute("SELECT count(*) AS n, count(*) FILTER (WHERE status='rejected') AS rej, "
                          "count(*) FILTER (WHERE status='accepted') AS acc FROM incidents WHERE run_id=%s",
                          (inj["rid"],)).fetchone()
            inj_rev = {"n": r["n"], "rejected": r["rej"], "accepted": r["acc"], "precision": reviewed(r["n"], r["rej"])}
        runs = c.execute(
            "SELECT r.id, r.mode, r.started_at, r.ended_at, r.updated_at, r.trades, "
            "(SELECT count(*) FROM incidents i WHERE i.run_id=r.id) AS incidents, "
            "(SELECT count(*) FROM alerts a WHERE a.run_id=r.id AND a.status='sent') AS sent, "
            "(SELECT count(*) FROM alerts a WHERE a.run_id=r.id AND a.status='suppressed') AS suppressed "
            "FROM runs r WHERE r.mode IN ('live','replay_clean') ORDER BY r.id DESC LIMIT 12").fetchall()
        alerts = c.execute("SELECT a.*, i.dedupe_key FROM alerts a JOIN incidents i ON i.id=a.incident_id "
                           "ORDER BY a.id DESC LIMIT 40").fetchall()
    flow = None
    items = list(L["flow"].items())
    if items:
        end = max(k for k, _ in items)
        start = end - 299
        cur = [(k, n) for k, n in items if k >= start]
        f = bars(cur, 1, start * 1000, (end + 1) * 1000, 1000, 150, 46, 10, 8, 22)
        recent = sum(n for k, n in cur if k > end - 10) / 10
        flow = dict(f, rate=round(recent, 1), peak=max(n for _, n in cur),
                    t0=datetime.fromtimestamp(start, tz=timezone.utc).strftime("%H:%M:%S"),
                    t1=datetime.fromtimestamp(end, tz=timezone.utc).strftime("%H:%M:%S"))
    return templates.TemplateResponse(request, "dashboard.html", dict(
        flow=flow, live=L, age=age, inj=inj, inj_rev=inj_rev, runs=runs, alerts=alerts, symbol=config.SYMBOL,
        inj_delay=delay_breakdown(inj) if inj else None, inj_note=precision_note(inj) if inj else None))


@app.get("/runs/{run_id}")
def report(request: Request, run_id: int):
    with db.connect() as c:
        run = c.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
        if not run:
            raise HTTPException(404, "no such run")
        # LIMITed so the planner walks incidents_event_time_idx instead of sorting the whole table
        incs = c.execute("SELECT * FROM incidents WHERE run_id=%s ORDER BY event_time, id LIMIT %s",
                         (run_id, PAGE_LIMIT + 1)).fetchall()
        tot = c.execute("SELECT code, count(*) AS n, count(*) FILTER (WHERE status='rejected') AS rej "
                        "FROM incidents WHERE run_id=%s GROUP BY code", (run_id,)).fetchall()
        truncated = len(incs) > PAGE_LIMIT
        incs = incs[:PAGE_LIMIT]
        score = c.execute("SELECT * FROM scores WHERE run_id=%s", (run_id,)).fetchone()
    series = run["series"]
    chart = None
    flow_chart = None
    if len(series) >= 2:
        W, H, L, R, T, B = 1000, 340, 70, 20, 16, 34
        t0, t1 = series[0][0], series[-1][0]
        ps = [p for _, p in series]
        lo, hi = min(ps), max(ps)
        pad = (hi - lo) * 0.08 or 1
        lo, hi = lo - pad, hi + pad
        X = lambda t: L + (t - t0) / max(1, t1 - t0) * (W - L - R)
        Y = lambda p: T + (hi - p) / (hi - lo) * (H - T - B)
        pts = " ".join(f"{X(t):.1f},{Y(p):.1f}" for t, p in series)
        marks = []
        for i in incs:
            ms = int(i["event_time"].timestamp() * 1000)
            ms = min(max(ms, t0), t1)
            near = min(series, key=lambda s: abs(s[0] - ms))
            marks.append({"x": round(X(ms), 1), "y": round(Y(near[1]), 1), "code": i["code"], "id": i["id"]})
        yt = [{"y": round(Y(v), 1), "label": f"{v:,.2f}"} for v in (lo + (hi - lo) * k / 4 for k in range(5))]
        xt = [{"x": round(L + (W - L - R) * k / 4, 1),
               "label": datetime.fromtimestamp((t0 + (t1 - t0) * k / 4) / 1000, tz=timezone.utc).strftime("%H:%M:%S")}
              for k in range(5)]
        chart = dict(W=W, H=H, L=L, R=R, T=T, B=B, pts=pts, marks=marks, yt=yt, xt=xt)
        fl = run["flow"] or {}
        if fl.get("b"):
            FH, FB = 170, 22
            fb = bars(fl["b"], fl["w"], t0, t1, W, FH, L, R, T, FB)
            flow_chart = dict(fb, H=FH, B=FB, W=W, L=L, R=R, T=T,
                              marks=[{"x": m["x"], "code": m["code"], "id": m["id"]} for m in marks], width_s=fl["w"])
    counts = {c: 0 for c in CODES}
    for r in tot:
        counts[r["code"]] = r["n"]
    total = sum(counts.values())
    rejected = sum(r["rej"] for r in tot)
    cases = score["cases"] if score else []
    explained_by = {}
    if score:
        for i in incs:
            row = {"code": i["code"], "dedupe_key": i["dedupe_key"]}
            explained_by[i["id"]] = next((k + 1 for k, cs in enumerate(cases) if matches(row, cs)), None)
    return templates.TemplateResponse(request, "report.html", dict(
        run=run, incs=incs, chart=chart, flow_chart=flow_chart, counts=counts, score=score, cases=cases,
        explained_by=explained_by, prec_rev=reviewed(total, rejected), rejected=rejected,
        total=total, truncated=truncated, page_limit=PAGE_LIMIT,
        delay=delay_breakdown(score) if score else None, pnote=precision_note(score) if score else None,
        minted=shown_token(request.query_params.get("token"))))


@app.post("/review/token")
async def mint_token(request: Request):
    """Mint one single-use token for one run. The plaintext goes to the run page once and is never stored."""
    ip = request.client.host if request.client else "-"
    if not may_mint(ip):
        raise HTTPException(429, f"too many review tokens: {MINT_LIMIT} a minute per IP")
    form = parse_qs((await request.body()).decode("utf-8", "replace"), keep_blank_values=True)
    try:
        run_id = int(form.get("run_id", [""])[0])
    except ValueError:
        raise HTTPException(400, "bad run id")
    with db.connect() as c:
        if not c.execute("SELECT id FROM runs WHERE id=%s", (run_id,)).fetchone():
            raise HTTPException(404, "no such run")
        token = "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(TOKEN_LEN))
        c.execute("INSERT INTO review_tokens (token_hash, run_id, expires_at) "
                  "VALUES (%s, %s, now() + make_interval(secs => %s))",
                  (token_hash(token), run_id, TOKEN_TTL_S))
    return RedirectResponse(f"/runs/{run_id}?token={token}#review", status_code=303)


@app.post("/incidents/{incident_id}/{status}")
async def review(request: Request, incident_id: int, status: str):
    if status not in ("accepted", "rejected", "open"):
        raise HTTPException(400, "bad status")
    form = parse_qs((await request.body()).decode("utf-8", "replace"), keep_blank_values=True)
    token = form.get("token", [""])[0].strip().upper()
    if not token:
        raise HTTPException(403, "a review token is required: generate one on the run page")
    with db.connect() as c, c.transaction():
        row = c.execute("SELECT id, run_id, used_at, expires_at FROM review_tokens WHERE token_hash=%s FOR UPDATE",
                        (token_hash(token),)).fetchone()
        if not row:
            raise HTTPException(403, "that review token is not valid: generate one on the run page")
        if row["used_at"]:
            raise HTTPException(409, "that review token has already been used: generate a new one")
        if row["expires_at"] <= datetime.now(timezone.utc):
            raise HTTPException(403, "that review token has expired: generate a new one")
        # spend the token and change the status together, and only on an incident in the token's own run
        c.execute("UPDATE review_tokens SET used_at=now() WHERE id=%s", (row["id"],))
        upd = c.execute("UPDATE incidents SET status=%s WHERE id=%s AND run_id=%s RETURNING run_id",
                        (status, incident_id, row["run_id"])).fetchone()
        if not upd:
            raise HTTPException(404, "no such incident in this run")
    return RedirectResponse(f"/runs/{upd['run_id']}#i{incident_id}", status_code=303)


@app.post("/inject")
def inject():
    run_id = services.injection_run(seed=int(time.time()) % 100000)
    return RedirectResponse(f"/runs/{run_id}", status_code=303)
