# System Design — Hands-on Examples

A collection of small, self-contained system-design examples. Each example lives in its own folder and runs with a single `docker compose up`, so you can pick any one, read the README, and play with it in minutes.

## Why this repo exists

Reading about system-design concepts is useful. Watching them behave — token buckets refilling, cache hit-rates climbing, replicas lagging — is better. Every example here is built around making the concept **observable**: a load generator you can tune, services named by their role, logs that show what each layer is doing.

## Examples

| # | Topic | What you'll see |
|---|---|---|
| [01](examples/01-rate-limiter/) | **Rate Limiter** (Token Bucket on Redis, 2-replica limiter in front of an app) | Bursts getting absorbed, refill behavior, one global limit enforced across replicas |

(More to come.)

## Running any example

```bash
cd examples/<NN>-<name>
cp .env.example .env
docker compose up -d --build
# ... follow the example's README for demo commands ...
docker compose down -v
```

Each example picks a unique port range (example 01 uses `:8001` for the edge, `:8002` for the browser dashboard, and `:6381` for Redis) so you can run several in parallel if you want to compare them.

## Requirements

- Docker Desktop (or any Docker engine) with Docker Compose v2.
- That's it. No host-side Python, Redis, or Node installs needed — every example builds everything it needs inside containers.

## Repo layout

```
system-design/
├── README.md          # this file
├── CLAUDE.md          # conventions for contributors / AI assistants
└── examples/
    └── 01-rate-limiter/
```

## Contributing a new example

See [CLAUDE.md](CLAUDE.md) for the conventions each example folder should follow (naming, structure, README sections).
