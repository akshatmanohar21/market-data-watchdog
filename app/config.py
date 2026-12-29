import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env():
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_env()
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://watchdog:watchdog@localhost:5433/watchdog")
PORT = int(os.environ.get("PORT", "8078"))
SYMBOL = os.environ.get("SYMBOL", "BTCUSDT").upper()
# Shared secret the review endpoints require. Empty means review is disabled; run.py generates one into .env.
REVIEW_TOKEN = os.environ.get("REVIEW_TOKEN", "")
STREAM_URL = f"wss://data-stream.binance.vision/ws/{SYMBOL.lower()}@trade"
REST_URL = f"https://data-api.binance.vision/api/v3/trades?symbol={SYMBOL}&limit=1000"
DATA_DIR = ROOT / "data"
RECORDING = DATA_DIR / f"stream_{SYMBOL.lower()}.jsonl"
LIVE_LOG = DATA_DIR / f"live_{SYMBOL.lower()}.jsonl"
