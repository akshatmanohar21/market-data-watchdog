from statistics import mean, median

from .injector import KINDS


def anchor_of(dedupe_key):
    return int(dedupe_key.rsplit(":", 1)[1])


def matches(inc, case):
    return inc["code"] in case["expected"] and case["id_lo"] <= anchor_of(inc["dedupe_key"]) <= case["id_hi"]


def score(incidents, cases):
    """incidents: rows from the injection run (id, code, dedupe_key, delay_ms). Returns the score dict.
    A case is caught only when a detection with its own rule's code matches it; the secondary id-gap
    detections that a stale window or a reorder legitimately leaves behind are listed, and count as
    explained for precision, but cannot stand in for the rule that was supposed to fire."""
    explained = set()
    case_rows, delays = [], []
    for c in cases:
        ms = [i for i in incidents if matches(i, c)]
        explained.update(i["id"] for i in ms)
        prim = sorted((i for i in ms if i["code"] == c["primary"]), key=lambda i: i["delay_ms"])
        caught = bool(prim)
        delay = prim[0]["delay_ms"] if caught else None
        if caught:
            delays.append(delay)
        case_rows.append({**c, "caught": caught, "delay_ms": delay,
                          "detections": [{"id": i["id"], "code": i["code"], "delay_ms": i["delay_ms"]} for i in ms]})
    per_rule = {}
    for k in KINDS:
        rows = [r for r in case_rows if r["kind"] == k]
        d = [r["delay_ms"] for r in rows if r["caught"]]
        per_rule[k] = {"injected": len(rows), "caught": sum(r["caught"] for r in rows),
                       "mean_delay_ms": mean(d) if d else None}
    nd = len(incidents)
    return {
        "faults": len(cases), "detections": nd, "explained": len(explained),
        "precision": len(explained) / nd if nd else 1.0,
        "recall": sum(r["caught"] for r in case_rows) / len(cases) if cases else 0.0,
        "mean_delay_ms": mean(delays) if delays else 0.0,
        "median_delay_ms": median(delays) if delays else 0.0,
        "per_rule": per_rule, "cases": case_rows,
    }
