"""One command: python run.py. Creates schema, records/replays a sample, seeds, starts the live feed, serves the dashboard."""
import uvicorn

from app import config, db, services


def main():
    print("waiting for database ...", flush=True)
    db.wait_for_db(30)
    db.init_schema()
    services.ensure_recording()
    services.seed_if_empty()
    services.start_live()
    print(f"dashboard: http://localhost:{config.PORT}/", flush=True)
    uvicorn.run("app.web:app", host="0.0.0.0", port=config.PORT, log_level="warning")


if __name__ == "__main__":
    main()
