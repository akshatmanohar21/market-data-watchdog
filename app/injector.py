"""Corrupt a real recording in named ways and keep the ground truth.
Twelve faults, two of each kind, spread across the stream, from a seed."""
import random
from dataclasses import replace
from statistics import median

KINDS = ["missing", "stale", "duplicate", "reorder", "price", "volume"]
PRIMARY = {"missing": "MISSING_TRADES", "stale": "STALE_FEED", "duplicate": "DUPLICATE_TRADE",
           "reorder": "OUT_OF_ORDER", "price": "PRICE_SPIKE", "volume": "VOLUME_SPIKE"}
# a stale window and a reorder also leave an id gap behind them; that is legitimate, not noise
EXPECTED = {"missing": {"MISSING_TRADES"}, "stale": {"STALE_FEED", "MISSING_TRADES"},
            "duplicate": {"DUPLICATE_TRADE"}, "reorder": {"OUT_OF_ORDER", "MISSING_TRADES"},
            "price": {"PRICE_SPIKE"}, "volume": {"VOLUME_SPIKE"}}
WARM = 120      # trades before the first fault so the rolling windows are full enough
MIN_GAP = 45    # clean trades between faults so one fault never explains another
TAIL = 60


def _stale_span(trades, s, win_ms):
    e = s
    while e < len(trades) and trades[e].ts < trades[s].ts + win_ms:
        e += 1
    return e - s


def inject(trades, seed, attempts=200):
    """Deterministic per seed. A layout that does not fit is retried with a derived sub-seed."""
    err = None
    for k in range(attempts):
        try:
            return _inject(trades, random.Random(f"{seed}:{k}"))
        except ValueError as e:
            err = e
    raise err


def _inject(trades, rng):
    n = len(trades)
    kinds = KINDS * 2
    rng.shuffle(kinds)
    rate = n / max(1, (trades[-1].ts - trades[0].ts) / 1000)  # trades per second, for span estimates
    est = {"missing": 58, "stale": int(10.5 * rate), "duplicate": 1, "reorder": 41, "price": 1, "volume": 1}

    plan, cursor = [], WARM
    for i, kind in enumerate(kinds):
        rest = kinds[i:]
        need = sum(est[k] for k in rest) + len(rest) * MIN_GAP + TAIL
        free = n - cursor - need
        if free < 0:
            raise ValueError("recording too short to place 12 faults; record a longer sample")
        extra = int(rng.uniform(0, 1.5 * free / len(rest)))
        s = cursor + MIN_GAP + extra
        spec = {"kind": kind, "start": s}
        if kind == "missing":
            spec["count"] = rng.choice([25, 60, 90]); span = spec["count"]
        elif kind == "stale":
            spec["window_s"] = rng.randint(9, 12); span = _stale_span(trades, s, spec["window_s"] * 1000)
        elif kind == "reorder":
            spec["hold"] = rng.choice([15, 40]); span = spec["hold"] + 1
        elif kind == "price":
            spec["factor"] = rng.choice([1.004, 1.0055, 0.996]); span = 1
        elif kind == "volume":
            spec["notional"] = rng.choice([220_000, 380_000]); span = 1
        else:
            span = 1
        if s + span + TAIL > n:
            raise ValueError("recording too short to place 12 faults; record a longer sample")
        spec["span"] = span
        plan.append(spec)
        cursor = s + span

    by_start = {p["start"]: p for p in plan}
    out, cases, i = [], [], 0
    while i < n:
        p = by_start.get(i)
        if not p:
            out.append(trades[i]); i += 1; continue
        k, s, span = p["kind"], p["start"], p["span"]
        t = trades[s]
        case = {"kind": k, "primary": PRIMARY[k], "expected": sorted(EXPECTED[k]), "params": {
            x: v for x, v in p.items() if x not in ("kind", "start", "span")}}
        if k == "missing" or k == "stale":
            a, b = trades[s].id, trades[s + span - 1].id
            case.update(id_lo=a - 1 if k == "stale" else a, id_hi=b, dropped=[a, b], count=span,
                        event_ms=trades[s - 1].ts)
            i = s + span
        elif k == "duplicate":
            out += [t, t]
            case.update(id_lo=t.id, id_hi=t.id, event_ms=t.ts); i += 1
        elif k == "reorder":
            out += trades[s + 1:s + 1 + p["hold"]] + [t]
            case.update(id_lo=t.id, id_hi=t.id, event_ms=t.ts); i = s + span
        elif k == "price":
            out.append(replace(t, price=round(t.price * p["factor"], 2)))
            case.update(id_lo=t.id, id_hi=t.id, event_ms=t.ts); i += 1
        else:
            out.append(replace(t, qty=round(p["notional"] / t.price, 8)))
            case.update(id_lo=t.id, id_hi=t.id, event_ms=t.ts); i += 1
        cases.append(case)
    return out, cases
