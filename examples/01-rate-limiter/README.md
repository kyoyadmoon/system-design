# 01 — Rate Limiter (Token Bucket on Redis)

A runnable rate limiter demo with a browser visualizer. A dedicated `limiter` service sits in front of an `app`, uses Redis + Lua to decide accept/reject, and can run multiple limiter replicas while still enforcing one global limit.

For the implementation walkthrough, read [docs/deep-dive.md](docs/deep-dive.md).

## Quick start

```bash
docker compose up -d --build
open http://localhost:8002
```

If you are not on macOS, open `http://localhost:8002` manually in your browser.

Verify the API path:

```bash
curl -s localhost:8001/healthz | jq
curl -i localhost:8001/api
```

Tear down:

```bash
docker compose down -v
```

## What to look for

- `BUCKET_SIZE` controls how much burst traffic can pass immediately.
- `REFILL_RATE_PER_SEC` controls the sustained accept rate.
- Accepted requests consume 1 token and are proxied to `app`.
- Rejected requests return `429` from the limiter and never reach `app`.
- Scaling `limiter` replicas should split traffic across instances, but should not raise the global allowed rate.

## Architecture

```mermaid
flowchart LR
    LG[loadgen<br/>load.py] --> E[edge<br/>Nginx :8001]
    B[browser :8002] -- POST /demo/* --> D[dashboard<br/>FastAPI]
    D -- httpx --> E
    E --> L1[limiter-1<br/>FastAPI]
    E --> L2[limiter-2<br/>FastAPI]
    L1 -- EVAL Lua --> R[(redis :6381<br/>atomic coordinator)]
    L2 -- EVAL Lua --> R
    L1 -- PUBLISH rl:events --> R
    L2 -- PUBLISH rl:events --> R
    L1 -- proxy on accept --> A[app<br/>FastAPI]
    L2 -- proxy on accept --> A
    R -- SUBSCRIBE rl:events --> D
    D -. SSE /events .-> B

    classDef stateless fill:#e8f5e9,stroke:#43a047
    classDef stateful fill:#fff3e0,stroke:#fb8c00
    classDef protected fill:#e3f2fd,stroke:#1976d2
    class L1,L2,D stateless
    class R stateful
    class A protected
```

Read it left to right:

- `edge` is the Nginx API entrypoint on `localhost:8001`.
- `limiter` replicas are stateless. Every request goes to Redis for the token bucket decision.
- `Redis` is the source of truth for bucket state and runs the Lua script atomically.
- `app` only receives accepted requests.
- `dashboard` serves `http://localhost:8002`, subscribes to limiter events, and streams them to the browser with SSE.
- `loadgen` is an optional CLI traffic generator for repeatable scenarios.

## Browser visualizer

The visualizer has five controls:

| Button | Traffic | Expected behavior |
|---|---:|---|
| `Send 1 request` | 1 request | Consumes 1 token if the bucket is not empty. |
| `Drain then refill` | Resets the demo bucket, then sends `BUCKET_SIZE` requests immediately | Drains the bucket to near zero, then shows refill at the configured `REFILL_RATE_PER_SEC`. |
| `Overflow capacity` | Sends more than the current `BUCKET_SIZE` immediately, then continues at the current refill rate for a short tail | The initial burst should create `429`; the tail shows recovery as new tokens become available. |
| `Hold overload` | Sends sustained traffic above the current refill rate | Drains the bucket over time, then accepted traffic settles near the configured refill rate. |
| `Reset demo bucket` | Deletes the dashboard demo bucket key | Resets the visualizer counters and starts the demo client from a full bucket. |

The dashboard reads the active limiter config from `/config`, then updates button labels and scenario parameters from the current `BUCKET_SIZE` and `REFILL_RATE_PER_SEC`. The bucket fill syncs to real Redis decisions. Between events, the browser advances the fill locally in 100ms ticks; with `REFILL_RATE_PER_SEC=1`, that visible step is 0.1 token per tick.

## CLI scenarios

Use `loadgen` when you want terminal output or repeatable scripted traffic. You can keep the dashboard open while these run; the browser will show the same limiter events.

```bash
docker compose run --rm --no-deps loadgen ./scenarios.sh steady
docker compose run --rm --no-deps loadgen ./scenarios.sh burst
docker compose run --rm --no-deps loadgen ./scenarios.sh sustained
```

Scale out the limiter and verify the limit is still global:

```bash
docker compose up -d --scale limiter=2 --no-recreate
docker compose run --rm --no-deps loadgen ./scenarios.sh scale-out
docker compose up -d --scale limiter=1 --no-recreate
```

The `instances` column should show traffic split across limiter replicas, while the `200` count remains bounded by the shared Redis bucket.

## Tuning

Create or edit `.env`, then restart the stack:

```bash
BUCKET_SIZE=50
REFILL_RATE_PER_SEC=10
docker compose up -d
```

## Further reading

- [Deep dive for this example](docs/deep-dive.md)
- Stripe — [Scaling your API with rate limiters](https://stripe.com/blog/rate-limiters)
- Cloudflare — [How we built rate limiting capable of scaling to millions of domains](https://blog.cloudflare.com/counting-things-a-lot-of-different-things/)
- Figma — [An alternative approach to rate limiting](https://www.figma.com/blog/an-alternative-approach-to-rate-limiting/)
- Redis — [EVAL command](https://redis.io/docs/latest/commands/eval/)
