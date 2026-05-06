# System Design — Hands-on Examples

This repo contains small, self-contained system-design examples. Each example has its own README with the runnable demo, architecture walkthrough, and implementation notes.

## Available examples

| # | Topic | What you'll see |
|---|---|---|
| [01](examples/01-rate-limiter/) | **Rate Limiter** (Token Bucket on Redis, 2-replica limiter in front of an app) | Browser visualizer at `http://localhost:8002`, bursts getting absorbed, refill behavior, one global limit enforced across replicas |

(More to come.)

## Requirements

- Docker Desktop (or any Docker engine) with Docker Compose v2.
- No host-side Python, Redis, or Node installs are required for the examples.

## Contributing a new example

See [CLAUDE.md](CLAUDE.md) for the conventions each example folder should follow (naming, structure, README sections).
