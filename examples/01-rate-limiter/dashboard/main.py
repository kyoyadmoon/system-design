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
    try:
        r = await service.state.http.get("/healthz")
        cfg = r.json().get("config", {})
        return {"ok": True, **cfg, "demo_client_id": DEMO_CLIENT_ID}
    except Exception as e:
        return {"ok": False, "error": str(e), "demo_client_id": DEMO_CLIENT_ID}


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
    total = int(rps * duration)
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


@service.post("/demo/steady")
async def demo_steady():
    if _scenario_lock.locked():
        return {"ok": False, "reason": "another scenario is running"}
    async with _scenario_lock:
        await _publish_control("scenario_start", {"scenario": "steady"})
        await _scenario_steady(rps=5, duration=5, client_id=DEMO_CLIENT_ID)
        await _publish_control("scenario_end", {"scenario": "steady"})
    return {"ok": True}


@service.post("/demo/burst")
async def demo_burst():
    if _scenario_lock.locked():
        return {"ok": False, "reason": "another scenario is running"}
    async with _scenario_lock:
        await _publish_control("scenario_start", {"scenario": "burst"})
        await _scenario_burst(burst=40, tail_rps=2, tail_duration=5, client_id=DEMO_CLIENT_ID)
        await _publish_control("scenario_end", {"scenario": "burst"})
    return {"ok": True}


@service.post("/demo/sustained")
async def demo_sustained():
    if _scenario_lock.locked():
        return {"ok": False, "reason": "another scenario is running"}
    async with _scenario_lock:
        await _publish_control("scenario_start", {"scenario": "sustained"})
        await _scenario_steady(rps=15, duration=5, client_id=DEMO_CLIENT_ID)
        await _publish_control("scenario_end", {"scenario": "sustained"})
    return {"ok": True}


@service.post("/demo/reset")
async def demo_reset():
    """Drop the demo client's bucket key so the next request sees a full bucket."""
    key = f"rl:tb:{DEMO_CLIENT_ID}"
    deleted = await service.state.redis.delete(key)
    await _publish_control("reset", {"deleted_keys": int(deleted)})
    return {"ok": True, "deleted": int(deleted)}


@service.post("/demo/single")
async def demo_single():
    """Fire exactly one request — useful for manual stepping through the algorithm."""
    cid = f"{DEMO_CLIENT_ID}-{uuid.uuid4().hex[:4]}" if False else DEMO_CLIENT_ID
    await _fire_one(cid)
    return {"ok": True}


# Static frontend mounted last so /healthz, /events, /demo/* take precedence.
service.mount("/", StaticFiles(directory="static", html=True), name="static")
