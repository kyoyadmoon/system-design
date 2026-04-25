"""Controlled HTTP traffic generator.

Produces three traffic shapes and prints a per-second accept/reject table so the
rate limiter's behavior is observable rather than abstract.

Usage:
    python load.py steady     --rps 10 --duration 5
    python load.py burst      --burst 40 --tail-rps 5 --tail-duration 5
    python load.py sustained  --rps 50 --duration 5
"""

import argparse
import asyncio
import os
import time
import uuid
from collections import defaultdict

import httpx

TARGET = os.getenv("TARGET_URL", "http://edge:8000/api")


class Tally:
    """Per-second breakdown of responses."""

    def __init__(self):
        self.buckets: dict[int, dict] = defaultdict(
            lambda: {"200": 0, "429": 0, "other": 0, "instances": defaultdict(int), "remaining": None}
        )
        self.t0 = time.monotonic()

    def record(self, status: int, instance: str | None, remaining: str | None):
        sec = int(time.monotonic() - self.t0) + 1
        b = self.buckets[sec]
        if status == 200:
            b["200"] += 1
        elif status == 429:
            b["429"] += 1
        else:
            b["other"] += 1
        if instance:
            b["instances"][instance] += 1
        if remaining is not None:
            b["remaining"] = remaining

    def print(self):
        print(f"{'t':>4} {'200':>6} {'429':>6} {'other':>6} {'remaining':>10}   instances")
        for sec in sorted(self.buckets):
            b = self.buckets[sec]
            inst_str = " ".join(f"{k}={v}" for k, v in sorted(b["instances"].items())) or "-"
            rem = f"{b['remaining']}" if b["remaining"] is not None else "-"
            print(f"{sec:>3}s {b['200']:>6} {b['429']:>6} {b['other']:>6} {rem:>10}   {inst_str}")
        totals = {
            "200": sum(b["200"] for b in self.buckets.values()),
            "429": sum(b["429"] for b in self.buckets.values()),
            "other": sum(b["other"] for b in self.buckets.values()),
        }
        print(f"{'tot':>4} {totals['200']:>6} {totals['429']:>6} {totals['other']:>6}")


async def fire_one(client: httpx.AsyncClient, client_id: str, tally: Tally):
    try:
        r = await client.get(TARGET, headers={"X-Client-Id": client_id})
        tally.record(
            r.status_code,
            r.headers.get("X-Instance-Id"),
            r.headers.get("X-RateLimit-Remaining"),
        )
    except Exception as e:
        tally.record(0, None, None)
        print(f"error: {e}")


async def run_steady(rps: float, duration: float, client_id: str):
    """Fire `rps` requests per second for `duration` seconds, evenly spaced."""
    tally = Tally()
    interval = 1.0 / rps
    total = int(rps * duration)
    async with httpx.AsyncClient(timeout=5.0) as client:
        tasks = []
        start = time.monotonic()
        for i in range(total):
            target_t = start + i * interval
            delay = target_t - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            tasks.append(asyncio.create_task(fire_one(client, client_id, tally)))
        await asyncio.gather(*tasks)
    tally.print()


async def run_burst(burst: int, tail_rps: float, tail_duration: float, client_id: str):
    """Fire `burst` requests as fast as possible, then `tail_rps` for `tail_duration`s."""
    tally = Tally()
    async with httpx.AsyncClient(timeout=5.0) as client:
        burst_tasks = [asyncio.create_task(fire_one(client, client_id, tally)) for _ in range(burst)]
        await asyncio.gather(*burst_tasks)
        # tail
        interval = 1.0 / tail_rps if tail_rps > 0 else 0
        total = int(tail_rps * tail_duration)
        start = time.monotonic()
        tail_tasks = []
        for i in range(total):
            target_t = start + i * interval
            delay = target_t - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            tail_tasks.append(asyncio.create_task(fire_one(client, client_id, tally)))
        await asyncio.gather(*tail_tasks)
    tally.print()


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="mode", required=True)

    s_steady = sub.add_parser("steady", help="constant RPS")
    s_steady.add_argument("--rps", type=float, required=True)
    s_steady.add_argument("--duration", type=float, required=True)

    s_burst = sub.add_parser("burst", help="burst then tail")
    s_burst.add_argument("--burst", type=int, required=True)
    s_burst.add_argument("--tail-rps", type=float, default=0.0)
    s_burst.add_argument("--tail-duration", type=float, default=0.0)

    s_sustained = sub.add_parser("sustained", help="alias for steady")
    s_sustained.add_argument("--rps", type=float, required=True)
    s_sustained.add_argument("--duration", type=float, required=True)

    p.add_argument("--client-id", default=f"demo-{uuid.uuid4().hex[:6]}")
    args = p.parse_args()

    print(f"target={TARGET}  client_id={args.client_id}  mode={args.mode}")
    if args.mode in ("steady", "sustained"):
        asyncio.run(run_steady(args.rps, args.duration, args.client_id))
    elif args.mode == "burst":
        asyncio.run(run_burst(args.burst, args.tail_rps, args.tail_duration, args.client_id))


if __name__ == "__main__":
    main()
