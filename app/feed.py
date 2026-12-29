"""Feed reader: Binance trade websocket -> normalised trades. Reconnects with backoff."""
import asyncio
import json
import time
from dataclasses import dataclass, asdict

import websockets

from . import config


@dataclass
class Trade:
    id: int
    price: float
    qty: float
    ts: int  # exchange trade time T, ms
    symbol: str
    buyer_maker: bool


BOUNDARY = "BOUNDARY"  # sentinel yielded after a disconnect: start a fresh sequence check


def normalise(msg: dict) -> Trade:
    return Trade(id=int(msg["t"]), price=float(msg["p"]), qty=float(msg["q"]),
                 ts=int(msg["T"]), symbol=msg["s"], buyer_maker=bool(msg["m"]))


def trade_from_line(line: str) -> Trade:
    return Trade(**json.loads(line))


async def stream(url: str = None, on_disconnect=None):
    """Async generator of Trade; yields BOUNDARY after each dropped connection."""
    url = url or config.STREAM_URL
    backoff = 1.0
    while True:
        try:
            async with websockets.connect(url, ping_interval=20, open_timeout=10) as ws:
                backoff = 1.0
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("e") == "trade":
                        yield normalise(msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            if on_disconnect:
                on_disconnect(repr(e))
        if on_disconnect:
            on_disconnect("closed")
        yield BOUNDARY
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 30.0)


def write_jsonl(path, trades):
    with open(path, "w") as f:
        for t in trades:
            f.write(json.dumps(asdict(t)) + "\n")


def read_jsonl(path):
    with open(path) as f:
        return [trade_from_line(l) for l in f if l.strip()]


async def record(path, seconds=90):
    """Record `seconds` of live trades to JSONL, one object per line."""
    t0 = time.time()
    n = 0
    with open(path, "w") as f:
        async for t in stream():
            if t is BOUNDARY:
                continue
            f.write(json.dumps(asdict(t)) + "\n")
            n += 1
            if time.time() - t0 >= seconds:
                break
    return n
