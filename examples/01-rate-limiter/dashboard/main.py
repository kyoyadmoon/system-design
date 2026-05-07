"""Dashboard service.

Three jobs:
1. Serve the static visualizer page (index.html + app.js + style.css).
2. Re-broadcast the limiter's Redis pub/sub channel as Server-Sent Events.
3. Trigger demo scenarios on request — fires real load against `edge`, so the
   dashboard's animations always reflect actual rate-limiter behavior, not a
   simulation.
"""

import asyncio
import json
import math
import os
import time
import uuid
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
EDGE_URL = os.getenv("EDGE_URL", "http://edge:8000")
DEMO_CLIENT_ID = os.getenv("BUCKET_KEY_CLIENT_ID", "dashboard-demo")
EVENTS_CHANNEL = "rl:events"


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = Redis.from_url(REDIS_URL, decode_responses=True)
    app.state.http = httpx.AsyncClient(base_url=EDGE_URL, timeout=5.0)
    try:
        yield
    finally:
        await app.state.http.aclose()
        await app.state.redis.aclose()


service = FastAPI(title="rl-dashboard", lifespan=lifespan)


@service.get("/healthz")
async def healthz():
    return {"ok": True, "service": "dashboard", "demo_client_id": DEMO_CLIENT_ID}


@service.get("/config")
async def config():
    """Surface limiter config so the frontend can size the bucket correctly."""
    cfg = await _limiter_config()
    return {"ok": True, **cfg, "scenario_plan": _scenario_plan(cfg), "demo_client_id": DEMO_CLIENT_ID}


async def _limiter_config() -> dict:
    """Read limiter config through edge, falling back to compose defaults."""
    try:
        r = await service.state.http.get("/healthz")
        cfg = r.json().get("config", {})
        return {
            "bucket_size": int(cfg.get("bucket_size", 20)),
            "refill_per_sec": float(cfg.get("refill_per_sec", 5)),
        }
    except Exception:
        return {"bucket_size": 20, "refill_per_sec": 5.0}


def _scenario_plan(cfg: dict) -> dict:
    bucket_size = max(1, int(cfg["bucket_size"]))
    refill_per_sec = max(0.1, float(cfg["refill_per_sec"]))
    sustained_rps = max(refill_per_sec * 3, refill_per_sec + 2)
    return {
        "drain_count": bucket_size,
        "burst_count": bucket_size + max(5, math.ceil(bucket_size * 0.25)),
        "burst_tail_rps": refill_per_sec,
        "burst_tail_duration": min(20, max(6, math.ceil(3 / refill_per_sec))),
        "sustained_rps": sustained_rps,
        "sustained_duration": min(20, max(5, math.ceil(bucket_size / (sustained_rps - refill_per_sec) + 3))),
    }


@service.get("/events")
async def events():
    """SSE stream: re-broadcasts every Redis pub/sub message verbatim."""

    async def stream():
        pubsub = service.state.redis.pubsub()
        await pubsub.subscribe(EVENTS_CHANNEL)
        try:
            # Initial hello so the browser knows the stream is live.
            yield f"event: hello\ndata: {json.dumps({'ts_ms': int(time.time() * 1000)})}\n\n"
            while True:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=15.0)
                if msg is None:
                    # heartbeat — keeps proxies and EventSource happy
                    yield f": ping\n\n"
                    continue
                data = msg.get("data")
                if isinstance(data, bytes):
                    data = data.decode()
                yield f"data: {data}\n\n"
        finally:
            await pubsub.unsubscribe(EVENTS_CHANNEL)
            await pubsub.close()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# ---------- scenario triggers ----------

# Track a single in-flight scenario so multiple button mashes don't pile up.
_scenario_lock = asyncio.Lock()


async def _fire_one(client_id: str):
    try:
        await service.state.http.get("/api", headers={"X-Client-Id": client_id})
    except Exception:
        pass


async def _scenario_steady(rps: float, duration: float, client_id: str):
    interval = 1.0 / rps
    total = max(1, round(rps * duration))
    start = asyncio.get_event_loop().time()
    tasks = []
    for i in range(total):
        target_t = start + i * interval
        delay = target_t - asyncio.get_event_loop().time()
        if delay > 0:
            await asyncio.sleep(delay)
        tasks.append(asyncio.create_task(_fire_one(client_id)))
    await asyncio.gather(*tasks, return_exceptions=True)


async def _scenario_burst(burst: int, tail_rps: float, tail_duration: float, client_id: str):
    burst_tasks = [asyncio.create_task(_fire_one(client_id)) for _ in range(burst)]
    await asyncio.gather(*burst_tasks, return_exceptions=True)
    if tail_rps > 0 and tail_duration > 0:
        await _scenario_steady(tail_rps, tail_duration, client_id)


async def _publish_control(kind: str, extra: dict | None = None):
    """Publish a synthetic control event so the frontend can react (e.g. clear)."""
    payload = {"ts_ms": int(time.time() * 1000), "control": kind}
    if extra:
        payload.update(extra)
    try:
        await service.state.redis.publish(EVENTS_CHANNEL, json.dumps(payload))
    except Exception:
        pass


async def _reset_demo_bucket() -> int:
    key = f"rl:tb:{DEMO_CLIENT_ID}"
    return int(await service.state.redis.delete(key))


@service.post("/demo/drain")
async def demo_drain():
    if _scenario_lock.locked():
        return {"ok": False, "reason": "another scenario is running"}
    plan = _scenario_plan(await _limiter_config())
    async with _scenario_lock:
        deleted = await _reset_demo_bucket()
        await _publish_control("reset", {"deleted_keys": deleted})
        await _publish_control("scenario_start", {"scenario": "drain", "count": plan["drain_count"]})
        await _scenario_burst(burst=plan["drain_count"], tail_rps=0, tail_duration=0, client_id=DEMO_CLIENT_ID)
        await _publish_control("scenario_end", {"scenario": "drain", "count": plan["drain_count"]})
    return {"ok": True, "count": plan["drain_count"]}


@service.post("/demo/steady")
async def demo_steady():
    return await demo_drain()


@service.post("/demo/burst")
async def demo_burst():
    if _scenario_lock.locked():
        return {"ok": False, "reason": "another scenario is running"}
    plan = _scenario_plan(await _limiter_config())
    async with _scenario_lock:
        await _publish_control("scenario_start", {"scenario": "burst", "burst": plan["burst_count"], "tail_rps": plan["burst_tail_rps"], "tail_duration": plan["burst_tail_duration"]})
        await _scenario_burst(burst=plan["burst_count"], tail_rps=plan["burst_tail_rps"], tail_duration=plan["burst_tail_duration"], client_id=DEMO_CLIENT_ID)
        await _publish_control("scenario_end", {"scenario": "burst", "burst": plan["burst_count"], "tail_rps": plan["burst_tail_rps"], "tail_duration": plan["burst_tail_duration"]})
    return {"ok": True, "burst": plan["burst_count"], "tail_rps": plan["burst_tail_rps"], "tail_duration": plan["burst_tail_duration"]}


@service.post("/demo/sustained")
async def demo_sustained():
    if _scenario_lock.locked():
        return {"ok": False, "reason": "another scenario is running"}
    plan = _scenario_plan(await _limiter_config())
    async with _scenario_lock:
        await _publish_control("scenario_start", {"scenario": "sustained", "rps": plan["sustained_rps"], "duration": plan["sustained_duration"]})
        await _scenario_steady(rps=plan["sustained_rps"], duration=plan["sustained_duration"], client_id=DEMO_CLIENT_ID)
        await _publish_control("scenario_end", {"scenario": "sustained", "rps": plan["sustained_rps"], "duration": plan["sustained_duration"]})
    return {"ok": True, "rps": plan["sustained_rps"], "duration": plan["sustained_duration"]}


@service.post("/demo/reset")
async def demo_reset():
    """Drop the demo client's bucket key so the next request sees a full bucket."""
    deleted = await _reset_demo_bucket()
    await _publish_control("reset", {"deleted_keys": deleted})
    return {"ok": True, "deleted": deleted}


@service.post("/demo/single")
async def demo_single():
    """Fire exactly one request — useful for manual stepping through the algorithm."""
    cid = f"{DEMO_CLIENT_ID}-{uuid.uuid4().hex[:4]}" if False else DEMO_CLIENT_ID
    await _fire_one(cid)
    return {"ok": True}


# Static frontend mounted last so /healthz, /events, /demo/* take precedence.
service.mount("/", StaticFiles(directory="static", html=True), name="static")
