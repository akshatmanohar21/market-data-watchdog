"""One command: python run.py. Creates schema, records/replays a sample, seeds, starts the live feed, serves the dashboard."""
import re
import secrets

import uvicorn

from app import config, db, services


def ensure_review_token():
    """Review is token-gated. If .env has no token, generate one and write it there (never printed)."""
    if config.REVIEW_TOKEN:
        return
    tok = secrets.token_urlsafe(24)
    env = config.ROOT / ".env"
    text = env.read_text() if env.exists() else ""
    if re.search(r"^REVIEW_TOKEN=.*$", text, re.M):
        text = re.sub(r"^REVIEW_TOKEN=.*$", f"REVIEW_TOKEN={tok}", text, flags=re.M)
    else:
        text = text + ("" if text.endswith("\n") or not text else "\n") + f"REVIEW_TOKEN={tok}\n"
    env.write_text(text)
    env.chmod(0o600)
    config.REVIEW_TOKEN = tok
    print("generated a review token and wrote it to .env (REVIEW_TOKEN)", flush=True)


def main():
    print("waiting for database ...", flush=True)
    ensure_review_token()
    db.wait_for_db(30)
    db.init_schema()
    services.ensure_recording()
    services.seed_if_empty()
    services.start_live()
    print(f"dashboard: http://localhost:{config.PORT}/", flush=True)
    uvicorn.run("app.web:app", host="0.0.0.0", port=config.PORT, log_level="warning")


if __name__ == "__main__":
    main()
