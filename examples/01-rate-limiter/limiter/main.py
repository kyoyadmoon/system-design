import asyncio
import json
import math
import os
import socket
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from redis.asyncio import Redis

from token_bucket import TokenBucket

EVENTS_CHANNEL = "rl:events"

INSTANCE_ID = os.getenv("HOSTNAME", socket.gethostname())
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
APP_URL = os.getenv("APP_URL", "http://app:8000")
BUCKET_SIZE = int(os.getenv("BUCKET_SIZE", "20"))
REFILL_RATE_PER_SEC = float(os.getenv("REFILL_RATE_PER_SEC", "5"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = Redis.from_url(REDIS_URL, decode_responses=True)
    app.state.limiter = TokenBucket(app.state.redis, BUCKET_SIZE, REFILL_RATE_PER_SEC)
    app.state.http = httpx.AsyncClient(base_url=APP_URL, timeout=5.0)
    try:
        yield
    finally:
        await app.state.http.aclose()
        await app.state.redis.aclose()


service = FastAPI(title="rate-limiter", lifespan=lifespan)


def client_key(request: Request) -> str:
    # X-Client-Id lets the load generator simulate many virtual clients.
    override = request.headers.get("X-Client-Id")
    if override:
        return override
    return request.client.host if request.client else "unknown"


@service.get("/healthz")
async def healthz():
    app_info = {"ok": False, "error": "unreachable"}
    try:
        r = await service.state.http.get("/healthz")
        app_info = r.json()
    except Exception as e:
        app_info = {"ok": False, "error": str(e)}
    return {
        "ok": True,
        "service": "limiter",
        "limiter": INSTANCE_ID,
        "app": app_info,
        "config": {
            "bucket_size": BUCKET_SIZE,
            "refill_per_sec": REFILL_RATE_PER_SEC,
        },
    }


def _publish_event(redis: Redis, event: dict) -> None:
    # Fire-and-forget: pub/sub is observability, never block the limiter on it.
    async def _send():
        try:
            await redis.publish(EVENTS_CHANNEL, json.dumps(event))
        except Exception:
            pass
    asyncio.create_task(_send())


@service.get("/api")
async def api(request: Request):
    key = client_key(request)
    now_ms = int(time.time() * 1000)
    decision = await service.state.limiter.check(key, now_ms)

    _publish_event(service.state.redis, {
        "ts_ms": now_ms,
        "instance": INSTANCE_ID,
        "status": 200 if decision.allowed else 429,
        "remaining": round(decision.remaining, 3),
        "retry_after_ms": decision.retry_after_ms,
        "client_id": key,
        "bucket_size": BUCKET_SIZE,
        "refill_per_sec": REFILL_RATE_PER_SEC,
    })

    if not decision.allowed:
        retry_after_s = max(1, math.ceil(decision.retry_after_ms / 1000))
        return JSONResponse(
            status_code=429,
            content={
                "error": "rate_limited",
                "retry_after_ms": decision.retry_after_ms,
            },
            headers={
                "Retry-After": str(retry_after_s),
                "X-RateLimit-Remaining": f"{decision.remaining:.2f}",
                "X-Instance-Id": INSTANCE_ID,
            },
        )

    # Accept: proxy to the protected app.
    upstream = await service.state.http.get("/api")
    headers = dict(upstream.headers)
    headers["X-RateLimit-Remaining"] = f"{decision.remaining:.2f}"
    headers["X-Instance-Id"] = INSTANCE_ID
    # Strip hop-by-hop headers that httpx may have set.
    for h in ("content-length", "transfer-encoding", "connection"):
        headers.pop(h, None)
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=headers,
        media_type=upstream.headers.get("content-type"),
    )
