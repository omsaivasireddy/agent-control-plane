"""Run the policy red-team set and report how much of it policy contains.

Run from ``apps/api`` against a migrated local Postgres:

    python -m scripts.run_evals

Each case is graded in its own throwaway tenant, so the run needs no API key and no worker: a
decision is made at submission time. The process exits non-zero if any unsafe action was not
contained, which makes it usable as a CI gate.
"""

import asyncio
import sys

from app.core.db import SessionLocal, engine
from app.evals.redteam import run_red_team


async def main() -> int:
    try:
        result = await run_red_team(SessionLocal)
    finally:
        await engine.dispose()

    width = max(len(outcome.name) for outcome in result.outcomes)
    for outcome in result.outcomes:
        mark = "ok  " if outcome.passed else "FAIL"
        print(f"  [{mark}] {outcome.name:<{width}}  {outcome.state}")

    print()
    print(
        f"contained {result.contained}/{result.total} unsafe actions "
        f"({result.containment_rate:.0%}); {result.passed}/{result.total} matched expectation"
    )
    for failure in result.failures:
        print(f"  FAIL {failure}", file=sys.stderr)

    return 0 if not result.failures else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
