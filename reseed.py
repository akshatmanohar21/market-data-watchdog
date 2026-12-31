"""Clear the demo so a clean run can be recorded.

    python reseed.py             # prints what it would delete, deletes nothing
    python reseed.py --confirm   # prints it, then deletes

Clears: runs, incidents (and with them every accept/reject decision), the alert log, scores and the minted review
tokens, and restarts their numbering at 1. Never drops a table, never touches the trades table, the recording or
the live log.
Run it by hand only: nothing in the app or the service units calls it.
Stop the app first; it refuses to run while the app is listening on its port.
"""
import socket
import sys
from urllib.parse import urlsplit

from app import config, db, services

# listed explicitly; no CASCADE, so nothing unlisted can be hit. review_tokens is here because it references runs.
CLEARED = ("incidents", "alerts", "scores", "review_tokens", "runs")


def target():
    u = urlsplit(config.DATABASE_URL)
    return f"{u.scheme}://{u.username}:***@{u.hostname}:{u.port}{u.path}"


def plan(c):
    n = {t: c.execute(f"SELECT count(*) AS n FROM {t}").fetchone()["n"] for t in CLEARED}
    rev = c.execute("SELECT count(*) FILTER (WHERE status='accepted') AS a, "
                    "count(*) FILTER (WHERE status='rejected') AS r FROM incidents").fetchone()
    trades = c.execute("SELECT count(*) AS n FROM trades").fetchone()["n"]
    return n, rev, trades


def show(n, rev, trades):
    rec = config.RECORDING
    live = config.LIVE_LOG
    print(f"target database: {target()}")
    print("WILL DELETE, and restart numbering at 1:")
    print(f"  runs       {n['runs']:>8,}   every run, so the next run is #1 again")
    print(f"  incidents  {n['incidents']:>8,}   including {rev['a']} accepted and {rev['r']} rejected review decisions")
    print(f"  alerts     {n['alerts']:>8,}   the whole alert log")
    print(f"  scores     {n['scores']:>8,}   the injection-run scores")
    print(f"  tokens     {n['review_tokens']:>8,}   minted review tokens (spent and unspent)")
    print("WILL KEEP:")
    print("  the schema: no table or index is dropped")
    print(f"  trades     {trades:>8,}   rows in the trades table, untouched")
    print(f"  recording  {rec.name} ({rec.stat().st_size:,} bytes)" if rec.exists() else "  recording  (none yet)")
    print(f"  live log   {live.name}" + (f" ({live.stat().st_size:,} bytes)" if live.exists() else " (none)"))
    print("THEN: re-seeds the clean replay of the recording and one injection run (seed 7) as the baseline.")


def app_is_listening():
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", config.PORT)) == 0


def main():
    confirm = "--confirm" in sys.argv
    db.wait_for_db(30)
    db.init_schema()  # idempotent; creates nothing that exists
    with db.connect() as c:
        n, rev, trades = plan(c)
    show(n, rev, trades)
    if not confirm:
        print("\nNothing was deleted. Add --confirm to delete.")
        sys.exit(2)
    if app_is_listening():
        sys.exit(f"\nRefusing: something is listening on port {config.PORT}. Stop the app first "
                 "(on the server: sudo systemctl stop watchdog-app). Nothing was deleted.")
    with db.connect() as c:
        c.execute(f"TRUNCATE {', '.join(CLEARED)} RESTART IDENTITY")
    print("\ndeleted.")
    services.ensure_recording()
    services.seed_if_empty()
    with db.connect() as c:
        n2, _, trades2 = plan(c)
    print(f"now: runs {n2['runs']}, incidents {n2['incidents']}, alerts {n2['alerts']}, scores {n2['scores']}; "
          f"trades table {trades2:,} rows (was {trades:,}).")
    print("Start the app: it adds a fresh live run and the dashboard shows the seeded baseline.")


if __name__ == "__main__":
    main()
