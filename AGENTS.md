# AGENTS.md — conventions for this repo

This is a learning repo of small, self-contained system-design examples. Every example should be readable in one sitting and runnable with a single `docker compose up`.

## Folder layout

- Each example lives under `examples/<NN>-<name>/` where `<NN>` is a zero-padded sequence number (`01`, `02`, ...).
- The example folder is **fully self-contained**. No cross-example imports. Copy-paste over coupling — each folder is a standalone lesson.
- Every example ships with, at minimum:
  - `docker-compose.yml`
  - `README.md`
  - source code (organized by service role)
  - a demo driver (load generator, client, or scenario script)
  - `.env.example` if the example has tunables

## Service naming

Name services after their **role**, not their implementation. A reader should be able to run `docker ps` and understand the architecture from the container names alone. Examples of good names: `edge`, `limiter`, `app`, `redis`, `loadgen`, `producer`, `consumer`, `cache`. Avoid generic names like `api`, `web`, `server1`.

## Port namespacing

Each example reserves its own port range on the host so multiple examples can run in parallel:

| Example | Host ports |
|---|---|
| 01-rate-limiter | `8001` (edge), `8002` (dashboard), `6381` (redis) |

When adding a new example, bump to the next free range (`8003`/`6382`, etc.).

## README structure

Every example's `README.md` should have these sections, roughly in order:

1. **Concept** — what this example teaches, in 2-3 paragraphs, with a real-world analogy.
2. **Why it's hard** — the non-obvious problem the design solves (race conditions, coordination, latency, etc.).
3. **Architecture** — a mermaid diagram plus a short request-flow narrative. Name every container.
4. **How to run** — copy-pasteable commands from a clean state.
5. **Scenarios to try** — each demo scenario with "what you should see and why".
6. **Trade-offs** — where possible, a table comparing the implemented approach against alternatives.
7. **Further reading** — links to authoritative sources (engineering blogs, papers).

## Code conventions

- Prefer **clarity over cleverness**. These are teaching artifacts.
- Add comments *only* where the "why" is non-obvious — race conditions, atomicity guarantees, tricky invariants. Don't narrate what the code does.
- Use `FastAPI` + `redis.asyncio` for Python services unless there's a reason not to.
- Keep each service's image small (`python:3.12-slim` base, copy only what's needed).

## Docker / Compose conventions

- Use named compose services matching the role names above.
- Always add a `healthcheck` on stateful services (Redis, databases).
- Expose only what the user needs on the host; use the compose network for inter-service communication.
- Demo drivers (`loadgen`, etc.) should be defined in compose so they can be invoked with `docker compose run --rm <name> ...` and share the internal network.

## Git

- Single initial commit per major milestone. Don't make partial commits of non-runnable scaffolds.
- Commit message style: `<type>: <description>` (e.g. `feat: add sliding-window cache example`, `docs: expand rate-limiter README`).
