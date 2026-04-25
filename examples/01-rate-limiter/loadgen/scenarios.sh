#!/usr/bin/env bash
# Curated scenarios that showcase token-bucket behavior through the
# limiter + edge stack. Each scenario prints a banner explaining what
# to watch for before firing load.py.

set -euo pipefail

SCENARIO="${1:-}"

banner() {
    echo ""
    echo "================================================================"
    echo "  SCENARIO: $1"
    echo "----------------------------------------------------------------"
    echo "$2"
    echo "================================================================"
    echo ""
}

case "$SCENARIO" in
    steady)
        banner "steady" "Fire 5 RPS for 5s. Configured refill is 5/sec with bucket=20.
Expected: all requests accepted (200); remaining hovers near capacity."
        python load.py steady --rps 5 --duration 5
        ;;

    burst)
        banner "burst" "Fire a 40-request burst, then 2 RPS for 5s.
Expected: the bucket (size 20 by default) absorbs the first ~20 requests as 200s,
the rest of the burst returns 429. During the tail, refill (5/sec) gradually
allows more 200s through."
        python load.py burst --burst 40 --tail-rps 2 --tail-duration 5
        ;;

    sustained)
        banner "sustained" "Fire 15 RPS for 5s. Configured refill is 5/sec.
Expected: after the initial bucket drains, the steady-state is ~5 accepts/sec
and ~10 rejects/sec — the limiter enforces the refill rate."
        python load.py sustained --rps 15 --duration 5
        ;;

    scale-out)
        banner "scale-out" "Fire 15 RPS for 5s against 2 limiter replicas.
Expected: the per-second 200 count is ~5 (same as 1 replica — limit is GLOBAL),
but the 'instances' column shows requests spread across limiter-1 AND limiter-2.
This proves the limit is coordinated in Redis, not per-process."
        python load.py sustained --rps 15 --duration 5
        ;;

    *)
        echo "Usage: $0 {steady|burst|sustained|scale-out}" >&2
        exit 1
        ;;
esac
