#!/usr/bin/env python3
"""Small standard-library HTTP keep-alive benchmark. Does not follow redirects.

Use /api/healthz as a client/HTTP baseline before testing cache or Redis paths.
Results describe this client and environment, not production capacity.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import math
import threading
import time
from urllib.parse import urlsplit


def percentile(values, percent):
    if not values:
        return None
    return round(values[max(0, math.ceil(len(values) * percent) - 1)], 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:28765")
    parser.add_argument("--path", default="/api/healthz")
    parser.add_argument("--method", choices=["GET", "HEAD"], default="GET")
    parser.add_argument("--requests", type=int, default=20000)
    parser.add_argument("--concurrency", type=int, default=32)
    parser.add_argument("--timeout", type=float, default=5)
    parser.add_argument("--warmup", type=int, default=5, help="unmeasured requests per connection")
    parser.add_argument("--expect-status", type=int, default=200)
    args = parser.parse_args()
    if args.requests <= 0 or args.concurrency <= 0 or args.warmup < 0 or args.timeout <= 0:
        parser.error("requests/concurrency/timeout must be positive, warmup nonnegative")
    target = urlsplit(args.base_url)
    if target.scheme not in ("http", "https") or not target.hostname:
        parser.error("base-url must be an HTTP(S) origin")
    if not args.path.startswith("/"):
        parser.error("path must begin with /")
    workers = min(args.requests, args.concurrency)
    barrier = threading.Barrier(workers + 1)
    factory = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection

    def worker(index):
        conn = factory(target.hostname, target.port, timeout=args.timeout)
        latencies, statuses, errors = [], Counter(), Counter()

        def perform():
            nonlocal conn
            try:
                conn.request(args.method, args.path, headers={
                    "User-Agent": "Linkvirel-stdlib-benchmark/1.0", "Connection": "keep-alive"})
                response = conn.getresponse()
                status = response.status
                response.read()
                return status, None
            except (OSError, http.client.HTTPException) as error:
                conn.close()
                conn = factory(target.hostname, target.port, timeout=args.timeout)
                return 0, type(error).__name__

        try:
            for _ in range(args.warmup):
                perform()
            barrier.wait()
            for _ in range(index, args.requests, workers):
                started = time.perf_counter()
                status, error = perform()
                latencies.append((time.perf_counter() - started) * 1000)
                statuses[status] += 1
                if error:
                    errors[error] += 1
            return latencies, statuses, errors
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(worker, i) for i in range(workers)]
        barrier.wait()
        # Start after all connections have completed unmeasured warmup.
        started = time.perf_counter()
        results = [future.result() for future in futures]
        elapsed = time.perf_counter() - started
    latencies, statuses, errors = [], Counter(), Counter()
    for samples, counts, exceptions in results:
        latencies.extend(samples)
        statuses.update(counts)
        errors.update(exceptions)
    latencies.sort()
    failures = args.requests - statuses[args.expect_status]
    print(json.dumps({
        "url": args.base_url.rstrip("/") + args.path,
        "method": args.method,
        "connection_reuse": "one keep-alive connection per worker; reconnect on transport error",
        "requests": args.requests, "concurrency": workers,
        "seconds": round(elapsed, 4), "qps": round(args.requests / elapsed, 2),
        "p50_ms": percentile(latencies, .50),
        "p95_ms": percentile(latencies, .95),
        "p99_ms": percentile(latencies, .99),
        "expected_status": args.expect_status, "failures": failures,
        "statuses": dict(statuses), "transport_errors": dict(errors),
        "note": "Local lightweight client result; compare /api/healthz baseline; not a production capacity guarantee.",
    }, ensure_ascii=False, indent=2))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
