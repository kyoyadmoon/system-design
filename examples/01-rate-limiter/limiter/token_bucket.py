"""Token bucket rate limiter, implemented as a Redis Lua script.

The entire check-and-decrement runs atomically on the Redis server: no two
limiter replicas can race on the same key, because Redis executes Lua scripts
one at a time relative to a given key space.

Bucket semantics:
    - Each key holds {tokens, last_refill_ts}.
    - On every request we first refill: tokens += (now - last_refill) * rate,
      capped at capacity.
    - If tokens >= 1, we consume 1 and return allowed=1.
    - Otherwise we return allowed=0 and a retry_after hint.
"""

from dataclasses import dataclass

from redis.asyncio import Redis

# KEYS[1] = bucket key
# ARGV = capacity, refill_per_sec, now_ms, ttl_sec
LUA_SCRIPT = """
local key            = KEYS[1]
local capacity       = tonumber(ARGV[1])
local refill_per_sec = tonumber(ARGV[2])
local now_ms         = tonumber(ARGV[3])
local ttl_sec        = tonumber(ARGV[4])

local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1])
local last_ts = tonumber(state[2])

if tokens == nil then
    tokens = capacity
    last_ts = now_ms
end

-- refill based on elapsed time
local elapsed_ms = math.max(0, now_ms - last_ts)
local refilled = (elapsed_ms / 1000.0) * refill_per_sec
tokens = math.min(capacity, tokens + refilled)

local allowed = 0
local retry_after_ms = 0
if tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
else
    -- how long until we have one token?
    local deficit = 1 - tokens
    retry_after_ms = math.ceil((deficit / refill_per_sec) * 1000)
end

redis.call('HMSET', key, 'tokens', tokens, 'ts', now_ms)
redis.call('EXPIRE', key, ttl_sec)

-- return as strings to preserve fractional tokens
return { allowed, tostring(tokens), retry_after_ms }
"""


@dataclass
class Decision:
    allowed: bool
    remaining: float
    retry_after_ms: int


class TokenBucket:
    def __init__(self, redis: Redis, capacity: int, refill_per_sec: float):
        self.redis = redis
        self.capacity = capacity
        self.refill_per_sec = refill_per_sec
        self._script = redis.register_script(LUA_SCRIPT)
        # if a client is idle for > this long we can drop their bucket
        self._ttl_sec = max(60, int(capacity / max(refill_per_sec, 0.001)) * 2)

    async def check(self, client_key: str, now_ms: int) -> Decision:
        result = await self._script(
            keys=[f"rl:tb:{client_key}"],
            args=[self.capacity, self.refill_per_sec, now_ms, self._ttl_sec],
        )
        allowed, tokens_str, retry_after_ms = result
        return Decision(
            allowed=bool(int(allowed)),
            remaining=float(tokens_str),
            retry_after_ms=int(retry_after_ms),
        )
