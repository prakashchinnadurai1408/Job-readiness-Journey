"""Bounded read-only report load harness; results are measurements, not SLA proof."""

import argparse
import asyncio
import json
import os
import statistics
import time
from urllib.parse import urlsplit
import httpx


async def measure(args):
    semaphore = asyncio.Semaphore(args.concurrency)
    durations = []
    failed = 0
    async with httpx.AsyncClient(
        timeout=60, trust_env=False, follow_redirects=False
    ) as client:

        async def sample():
            nonlocal failed
            async with semaphore:
                start = time.perf_counter()
                try:
                    response = await client.get(
                        args.url,
                        headers={
                            "Authorization": "Bearer " + os.environ["LOAD_TEST_TOKEN"]
                        },
                    )
                    if response.status_code != 200:
                        failed += 1
                except httpx.HTTPError:
                    failed += 1
                durations.append((time.perf_counter() - start) * 1000)

        await asyncio.gather(*(sample() for _ in range(args.requests)))
    ordered = sorted(durations)
    return dict(
        requests=len(ordered),
        concurrency=args.concurrency,
        failed=failed,
        p50_ms=round(statistics.median(ordered), 2),
        p95_ms=round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 2),
        maximum_ms=round(ordered[-1], 2),
        scope="Read-only reports; excludes billable providers and journey orchestration",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000/governance/analytics")
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Use only against an explicitly approved staging target",
    )
    args = parser.parse_args()
    url = urlsplit(args.url)
    if (
        url.scheme not in ("http", "https")
        or url.username
        or url.password
        or url.path != "/governance/analytics"
    ):
        parser.error("Use a report endpoint without embedded credentials")
    if url.hostname not in ("localhost", "127.0.0.1", "::1") and not args.allow_remote:
        parser.error(
            "Remote load requires an explicitly approved staging target and --allow-remote"
        )
    if not 1 <= args.requests <= 100000 or not 1 <= args.concurrency <= 5000:
        parser.error("Requests must be 1..100000 and concurrency 1..5000")
    print(json.dumps(asyncio.run(measure(args)), indent=2))


if __name__ == "__main__":
    main()
