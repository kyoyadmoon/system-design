# 01 — Rate Limiter (Token Bucket on Redis)

A working rate limiter you can watch. A dedicated `limiter` service sits in front of an `app`, uses Redis + a Lua token-bucket script to decide accept/reject, and horizontally scales to multiple replicas that all enforce **one global limit**. A small `loadgen` container fires controlled traffic so the behavior is visible, not theoretical.

---

## 1. What is a rate limiter?

A rate limiter is a gatekeeper: it lets through at most N operations per unit of time and rejects the rest. In a web service it protects downstream systems from overload, keeps cost under control, and shields you from abusive clients.

Real-world analogy: a coffee shop with one barista. The barista can make roughly one drink a minute. If ten people order at 9:00am, the first couple are served, the rest are told "sorry, come back in a bit." A well-designed shop doesn't collapse when a bus shows up — it paces the queue.

---

## 2. Why it's hard: atomicity

The naive implementation is:

```
count = GET counter
if count < LIMIT:
    SET counter = count + 1   # allow
else:
    reject
```

This has a classic race condition. If two limiter replicas see `count = 99` at the same moment, both think they're allowed to serve, both set it to `100`, and you've just served **101** requests while claiming a limit of 100.

The fix: the read-modify-write must be **atomic**. This example uses Redis Lua scripts (`EVAL`) — Redis runs the entire script server-side with no interleaving against the same key. Alternatives:

- `MULTI/EXEC` — transactions, but no conditional logic inside.
- `WATCH` — optimistic locking; requires client-side retry loops.
- **Lua** — one round-trip, atomic, supports branching. De-facto standard.

See [limiter/token_bucket.py](limiter/token_bucket.py) for the actual script.

---

## 3. Token Bucket (the algorithm we implement)

Imagine a bucket that holds up to `capacity` tokens. Tokens drip in at `refill_per_sec` per second (up to capacity). Every incoming request tries to take 1 token:

- If `tokens >= 1`: take one, allow the request.
- Else: reject, tell the client to retry after `(1 - tokens) / refill_per_sec` seconds.

```
tokens
  ^
C |████████\
  |        \           .-- burst: drained fast
  |         \_________.
  |                   \___
  |                       \___        .-- refill at rate R
  |                           \______/
  0 +------------------------------------> time
```

Two knobs:
- **`BUCKET_SIZE`** — how much burst to allow. Real APIs usually allow some; users click 5 links in a row.
- **`REFILL_RATE_PER_SEC`** — sustained throughput.

With `BUCKET_SIZE=20, REFILL_RATE_PER_SEC=5`: a client can fire 20 requests instantly, then is paced to 5/sec.

The Lua script (paraphrased):
```lua
state        = HMGET key 'tokens' 'ts'       -- read
refilled     = (now - state.ts) * rate       -- refill based on elapsed time
tokens       = min(capacity, state.tokens + refilled)
if tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
else
    retry_after = (1 - tokens) / rate
    allowed = 0
end
HMSET key tokens = tokens, ts = now          -- write
return { allowed, tokens, retry_after }
```

---

## 4. How this compares to other algorithms

Token Bucket isn't the only option. The others are worth understanding:

|  | Fixed Window | Sliding Window Log | Sliding Window Counter | **Token Bucket (implemented)** |
|---|---|---|---|---|
| **Idea** | count per wall-clock window (e.g. per minute) | store each request's timestamp, count those in trailing window | weighted average of current + previous window counts | tokens refill at rate R, consume 1/request |
| **Accuracy** | low — boundary bursts (2× the limit possible) | high | medium-high | medium-high |
| **Memory per key** | O(1) | O(N requests in window) | O(1) | O(1) |
| **Burst-friendly** | no | no | no | **yes** (up to capacity) |
| **Typical use** | quick ad-hoc limits | strict SLAs | scalable default in practice | APIs that want to allow short bursts |

**Fixed Window** is the simplest: `INCR key; EXPIRE key 60`. Its flaw: a client can send `LIMIT` requests in the last second of one window and `LIMIT` more in the first second of the next, effectively 2× the configured rate across a 2-second span.

**Sliding Window Log** fixes that by storing each request timestamp in a sorted set; on each request, it removes old entries and counts what's left. Accurate, but memory grows with traffic.

**Sliding Window Counter** approximates the log by keeping only two counters (current minute, previous minute) and computing a weighted sum. Cloudflare's well-known choice for scalable accuracy.

**Token Bucket** is preferred when the product wants to allow occasional bursts ("humans clicking fast") while still enforcing a sustained rate. That's the case for most public APIs.

---

## 5. Where does the limiter live? (Topology)

Three common placements:

**A. Middleware inside the app server**
```
edge → [app + limiter middleware] → redis
```
Simplest. But couples concerns; rejected traffic still reaches the app process; can't scale the limiter independently.

**B. Dedicated limiter service** ← *this demo*
```
edge → limiter → app
              ↓
            redis
```
Clean separation. Rejected traffic never touches the app. Limiter and app scale independently. One limiter can front multiple apps.

**C. Edge-level limiting (Envoy, Nginx `limit_req`, API gateway)**
```
edge[limit_req] → app
```
Most common in production. Lowest latency, language-agnostic, strongest isolation. But the algorithm is whatever the proxy ships; you can't easily inspect Lua internals. Great for scale, less great for learning.

|  | A: middleware | **B: dedicated service (this demo)** | C: edge |
|---|---|---|---|
| Separation of concerns | low | high | high |
| Extra network hop | none | 1 (LAN, ~1ms) | none |
| Independently scalable | no | yes | depends |
| Reusable across apps | no | yes | yes |
| Pedagogical clarity | medium | **high** | low (black box) |
| Production commonality | monoliths | microservices | most common overall |

---

## 6. Architecture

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

The dashed SSE edge and `rl:events` pub/sub channel are observability only — the limiter publishes one JSON event per decision (fire-and-forget), and any number of `dashboard` consumers can fan out the stream to connected browsers without affecting the rate-limiting hot path.

Request flow:
1. `loadgen` hits `edge:8001`.
2. `edge` (Nginx) round-robins to a `limiter` replica (re-resolves DNS every 5s so scale-out is picked up without restart).
3. `limiter` runs the token-bucket Lua script against `redis`.
   - Rejected: return `429` with `Retry-After`. `app` is never touched.
   - Accepted: proxy the request to `app`, return its response with added `X-RateLimit-Remaining` and `X-Instance-Id` headers.
4. `loadgen` tallies response codes per second and which limiter replica served each one.

### Why this scales horizontally
- **Limiter replicas are stateless** — no in-memory counters. Scale freely.
- **Redis is the single source of truth** — all buckets live there; Lua guarantees atomicity.
- **The limit is global** — doubling limiter replicas doesn't double the allowed rate. Proved below.
- **Redis is the next bottleneck.** Production next-steps: Redis Cluster with hash-sharding per limiter-key, or moving the limit to the edge (Option C).

---

## 7. Run the demo

```bash
cp .env.example .env
docker compose up -d --build
```

Verify:
```bash
curl -s localhost:8001/healthz | jq
# -> { "ok": true, "limiter": "...", "app": { "instance": "..." }, ... }

curl -i localhost:8001/api
# -> 200, with headers X-RateLimit-Remaining and X-Instance-Id
```

Tear down:
```bash
docker compose down -v
```

---

## 7.5 Interactive visualizer (browser)

Open **http://localhost:8002** for a live view:

- **Animated bucket** on the left — fill height tracks the *real* `tokens` value the Lua script just returned from Redis. Green ✓ flies out on each accept; red ✗ flashes on each reject.
- **Per-instance bar chart** — cumulative requests per `limiter-N`. Scale to 2 limiters and the bar splits.
- **Accept/reject line chart** — rolling 30-second per-second 200/429 counts.
- **Recent events log** — raw decisions as they stream over SSE.
- **Buttons** — `Single`, `Steady`, `Burst`, `Sustained`, `Reset`. They `POST /demo/*` to the `dashboard` service, which fires real HTTP load against `edge` from inside the compose network using `X-Client-Id: dashboard-demo`. The bucket you see drain is the same Redis key the loadgen scenarios touch.

How it works under the hood:
1. Each `limiter` decision publishes one JSON event to Redis channel `rl:events` (fire-and-forget, non-blocking).
2. The `dashboard` service `SUBSCRIBE`s and re-broadcasts every event over Server-Sent Events at `GET /events`.
3. The browser's `EventSource` updates the bucket fill, spawns animations, and feeds the charts.

Try it: open the page, click `Burst`, and watch the bucket drain to 0 in real time, then refill at the configured rate. Then in another terminal run `docker compose run --rm --no-deps loadgen ./scenarios.sh burst` — the same dashboard animates that traffic too, proving Redis pub/sub fans out cleanly across producers.

---

## 8. Scenarios to try

Each scenario prints a banner before firing traffic. Watch the table that follows — columns are per-second counts of `200` / `429`, the last-seen `remaining` tokens, and which limiter instance served the requests.

### Steady (under the rate)
```bash
docker compose run --rm --no-deps loadgen ./scenarios.sh steady
```
5 RPS for 5 seconds. Refill is 5/sec → all accepted, `remaining` hovers near capacity.

### Burst (show absorption)
```bash
docker compose run --rm --no-deps loadgen ./scenarios.sh burst
```
40-request burst, then 2 RPS for 5s. The first `BUCKET_SIZE` (default 20) requests are accepted, the rest return `429`. During the tail, the refill gradually lets more through.

### Sustained (over the rate)
```bash
docker compose run --rm --no-deps loadgen ./scenarios.sh sustained
```
15 RPS for 5s. After the bucket drains, steady state is ~5 accepts/sec and ~10 rejects/sec — the limiter is enforcing the refill rate.

### Scale out (the money shot)
```bash
docker compose up -d --scale limiter=2 --no-recreate
docker compose run --rm --no-deps loadgen ./scenarios.sh scale-out
```
Same 15 RPS test, now against 2 limiter replicas. The `instances` column shows requests split across `01-rate-limiter-limiter-1` and `01-rate-limiter-limiter-2`. **But the per-second `200` count is still ≈5** — proving the limit is coordinated in Redis, not per-process. Scaling the limiter doesn't scale the allowed rate.

Scale back down when you're done:
```bash
docker compose up -d --scale limiter=1 --no-recreate
```

---

## 9. Tuning

Edit `.env` and `docker compose up -d`:

```
BUCKET_SIZE=50          # bigger burst tolerance
REFILL_RATE_PER_SEC=10  # higher sustained rate
```

---

## 10. Further reading

- Stripe — [Scaling your API with rate limiters](https://stripe.com/blog/rate-limiters)
- Cloudflare — [How we built rate limiting capable of scaling to millions of domains](https://blog.cloudflare.com/counting-things-a-lot-of-different-things/)
- Figma — [An alternative approach to rate limiting](https://www.figma.com/blog/an-alternative-approach-to-rate-limiting/)
- [Redis EVAL / scripting docs](https://redis.io/docs/latest/commands/eval/)
