# Rate Limiter Deep Dive

This note explains the design behind [example 01](../README.md): why the limiter uses Token Bucket, why Redis Lua is used, how the request path works, and when limiter scale-out matters.

## Rate limiter concept

A rate limiter is a gatekeeper: it lets through at most N operations per unit of time and rejects the rest. In a web service it protects downstream systems from overload, keeps cost under control, and shields the app from abusive clients.

This demo uses a dedicated limiter service:

```text
edge -> limiter -> app
              |
            Redis
```

Rejected traffic stops at the limiter. The protected `app` only sees accepted requests.

## The atomicity problem

A naive limiter often starts like this:

```text
count = GET counter
if count < LIMIT:
    SET counter = count + 1
else:
    reject
```

That has a race condition. If two limiter replicas read `count = 99` at the same time, both can decide to allow the request and both can write back `100`. The system has now allowed 101 requests while claiming a limit of 100.

The fix is to make the read-modify-write operation atomic. This demo uses Redis Lua scripting through `EVAL`, so Redis performs the entire check-and-update sequence server-side without interleaving another command in the middle.

## Token Bucket algorithm

Each client has a bucket with two knobs:

- `BUCKET_SIZE`: maximum number of tokens the bucket can hold. This controls burst tolerance.
- `REFILL_RATE_PER_SEC`: how many tokens are added per second. This controls sustained throughput.

Every request costs 1 token:

```text
if tokens >= 1:
    consume 1 token
    allow
else:
    reject with 429
```

With the default values:

```text
BUCKET_SIZE=20
REFILL_RATE_PER_SEC=5
```

a client can send roughly 20 requests immediately when the bucket is full, then is paced to about 5 accepted requests per second.

The Lua script implements the refill using elapsed time:

```lua
elapsed_ms = math.max(0, now_ms - last_ts)
refilled = (elapsed_ms / 1000.0) * refill_per_sec
tokens = math.min(capacity, tokens + refilled)
```

The real Redis state is calculated at millisecond precision. The browser visualizer displays refill in 100ms ticks so the movement is readable. With `REFILL_RATE_PER_SEC=5`, the visual step is `5 * 0.1 = 0.5` token per tick. The next request always re-syncs the display to Redis's returned `remaining` value.

## Algorithm comparison

Token Bucket is not the only rate limiting algorithm.

|  | Fixed Window | Sliding Window Log | Sliding Window Counter | Token Bucket |
|---|---|---|---|---|
| Idea | Count per wall-clock window | Store each request timestamp | Approximate current + previous windows | Refill tokens over time |
| Accuracy | Low near boundaries | High | Medium-high | Medium-high |
| Memory per key | O(1) | O(N requests) | O(1) | O(1) |
| Burst support | No | No | Limited | Yes, up to capacity |

Fixed Window is simple but allows boundary bursts: a client can send `LIMIT` requests at the end of one window and another `LIMIT` at the start of the next. Sliding Window Log is accurate but memory grows with request volume. Sliding Window Counter is a scalable approximation. Token Bucket is a practical default when short bursts should pass but sustained traffic must be bounded.

## Limiter placement

There are three common places to enforce limits.

Middleware inside the app:

```text
edge -> [app + limiter middleware] -> Redis
```

This is simple, but rejected traffic still reaches the app process and limiter concerns are coupled to app code.

Dedicated limiter service, as used here:

```text
edge -> limiter -> app
              |
            Redis
```

This keeps the protected app isolated from rejected traffic and lets the limiter scale independently.

Edge-level limiting:

```text
edge[limit_req / gateway policy] -> app
```

This is common in production because it is close to the client and language-agnostic. It is less transparent for learning because the algorithm and state handling are hidden inside the proxy or gateway.

## Architecture walkthrough

The demo has seven roles:

- `loadgen`: optional CLI traffic producer for repeatable scenarios.
- `browser`: human-facing visualizer at `http://localhost:8002`.
- `dashboard`: serves the UI, exposes `/demo/*`, subscribes to Redis events, and streams events to the browser with SSE.
- `edge`: Nginx entrypoint at `localhost:8001`; round-robins to limiter replicas.
- `limiter-1` / `limiter-2`: stateless FastAPI replicas.
- `Redis`: authoritative bucket state and atomic Lua execution.
- `app`: protected backend reached only after an accepted decision.

The hot request path is:

1. `loadgen` or `dashboard` sends a request to `edge`.
2. `edge` forwards to one limiter replica.
3. The limiter executes the Redis Lua token bucket script.
4. If rejected, the limiter returns `429` with `Retry-After`.
5. If accepted, the limiter proxies to `app` and adds rate-limit headers.
6. The limiter publishes an observability event to Redis `rl:events`.
7. `dashboard` subscribes to those events and streams them to the browser.

The `rl:events` path is not part of the decision. It exists only so the browser can visualize what happened.

## Accept/reject path in code

[limiter/token_bucket.py](../limiter/token_bucket.py) owns the algorithm and Lua script. The script chooses one of two branches:

```lua
if tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
else
    retry_after_ms = ...
    allowed = 0
end
```

[limiter/main.py](../limiter/main.py) turns the decision into HTTP behavior:

```python
decision = await service.state.limiter.check(key, now_ms)
```

If `decision.allowed` is false, the handler returns `429` and does not call the protected app. If it is true, it proxies to the app:

```python
upstream = await service.state.http.get("/api")
```

This separation keeps the algorithm in `token_bucket.py` and the HTTP gateway behavior in `main.py`.

## Redis EVAL in this design

Lua itself is a general-purpose scripting language. Redis-specific here means Redis can execute Lua server-side through `EVAL` / `EVALSHA`.

For this limiter, Redis Lua is useful because it makes the full bucket update atomic:

1. read `tokens` and timestamp
2. compute refill from elapsed time
3. cap at `BUCKET_SIZE`
4. consume 1 token if available
5. write the new state
6. return `allowed`, `remaining`, and `retry_after_ms`

Redis also supports Redis Functions in Redis 7+, loaded with `FUNCTION LOAD` and called with `FCALL`. Functions are better when server-side logic is shared and managed as a named library. This demo keeps the Lua script next to the limiter code because the script is small and local to this service.

## Dashboard and loadgen

Start with the dashboard when learning. Its buttons generate real requests through `edge`, so it is enough to observe bucket drain, refill, accept, reject, and per-instance distribution.

Use `loadgen` when you want terminal output or repeatable scripted traffic. It prints per-second `200` / `429` counts, last seen remaining tokens, and limiter instance names. The dashboard can stay open while `loadgen` runs because all limiter decisions are published to Redis `rl:events`.

This distinction matters: dashboard is not the source of truth. Redis state and limiter decisions are the source of truth; dashboard is only observing and visualizing.

## Scaling limiter replicas

Scale out the limiter when the limiter layer needs more capacity or availability, not when you want to raise the rate limit.

Common reasons:

- limiter CPU is high because every incoming request must be parsed, checked, and answered
- limiter network I/O is high because each request talks to Redis, and accepted requests also proxy to `app`
- one limiter instance creates queueing latency at p95/p99
- one limiter instance is not enough for availability during crashes, deploys, or restarts
- production limiter logic grows to include API key lookup, per-plan limits, per-org limits, audit logging, or allow/block lists

Scale-out does not increase the allowed rate. The limit remains global because all limiter replicas read and write the same Redis bucket state.

Scale-out also does not help if Redis is the bottleneck. If Redis command latency, Redis CPU, or Redis ops/sec is saturated, adding more limiter replicas can make Redis pressure worse. At that point the next design step is Redis sharding/cluster, moving coarse limits to the edge, or reducing per-request Redis work.
