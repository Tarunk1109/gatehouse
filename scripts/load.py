#!/usr/bin/env python3
"""Measure N1's seven routes with persistent asynchronous HTTP clients."""

import argparse
import asyncio
from collections import Counter
from contextlib import AsyncExitStack
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import secrets
import stat
import sys
import tempfile
import time

import httpx


ROUTES = (
    "public_event_list", "public_event_detail", "order_detail", "org_order_list",
    "attendee_list", "ledger", "order_creation",
)
PATTERNS = (
    "GET /api/events", "GET /api/events/{eventId}", "GET /api/orders/{orderId}",
    "GET /api/orgs/{orgId}/orders",
    "GET /api/orgs/{orgId}/events/{eventId}/attendees",
    "GET /api/orgs/{orgId}/ledger", "POST /api/events/{eventId}/orders",
)
LISTS = {0, 3, 4, 5}


class LoadError(Exception):
    """Only messages constructed without remote input are displayed."""


def percentile(ordered, fraction):
    """Nearest rank, not interpolation."""
    return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)] if ordered else None


def summarize(samples, statuses, errors):
    ordered = sorted(samples)
    return {
        "count": len(samples),
        "status_counts": dict(sorted(statuses.items())),
        "errors": dict(sorted(errors.items())),
        "elapsed_ms": {
            "p50": percentile(ordered, 0.50),
            "p95": percentile(ordered, 0.95),
            "p99": percentile(ordered, 0.99),
            "max": ordered[-1] if ordered else None,
        },
    }


def save_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".gatehouse-load-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(report, stream, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


async def run(args, manifest, report):
    events = manifest["events"]
    orders = [order_id for event in events for order_id in event["order_ids"]]
    if (not manifest.get("seed_complete") or len(events) != 100 or len(orders) != 5000
            or manifest["counts"].get("tickets") != 10000
            or manifest["counts"].get("ledger_entries") != 5000):
        raise LoadError("Manifest must describe a complete, verified N1 seed")
    org_id = manifest["org_id"]
    auth = {"Authorization": f"Bearer {manifest['token']}"}
    route_counts = [0] * len(ROUTES)
    admitted = 0
    samples = [[] for _ in ROUTES]
    statuses = [Counter() for _ in ROUTES]
    errors = [Counter() for _ in ROUTES]
    cursor_requests = [0] * len(ROUTES)

    def select():
        nonlocal admitted
        route = admitted % len(ROUTES)
        admitted += 1
        ordinal = route_counts[route]
        route_counts[route] += 1
        return route, ordinal

    async def perform(client, cursors, route, ordinal, measured):
        event = events[ordinal % len(events)]
        event_id = event["id"]
        paths = (
            "/api/events", f"/api/events/{event_id}",
            f"/api/orders/{orders[ordinal % len(orders)]}",
            f"/api/orgs/{org_id}/orders",
            f"/api/orgs/{org_id}/events/{event_id}/attendees",
            f"/api/orgs/{org_id}/ledger", f"/api/events/{event_id}/orders",
        )
        path = paths[route]
        params = {}
        headers = {} if route in (0, 1) else dict(auth)
        kwargs = {"headers": headers, "params": params}
        if route in LISTS:
            if args.list_limit != 0:
                params["limit"] = args.list_limit
            if route == 0:
                params["org"] = manifest["org_slug"]
            if cursors.get(path):
                params["cursor"] = cursors[path]
                if measured:
                    cursor_requests[route] += 1
        method, expected = "GET", 200
        if route == 6:
            method, expected = "POST", 201
            headers["Idempotency-Key"] = secrets.token_hex(24)
            kwargs["json"] = {
                "items": [{"ticket_type_id": event["ticket_type_id"], "quantity": 1}],
            }
        error = None
        status = None
        started = time.perf_counter()
        try:
            response = await client.request(method, path, **kwargs)
            status = response.status_code
            if status != expected:
                error = f"unexpected_status_{status}"
            else:
                try:
                    body = response.json()
                    if not isinstance(body, dict):
                        raise ValueError
                    if route in LISTS:
                        if not isinstance(body.get("items"), list) or "next_cursor" not in body:
                            raise ValueError
                        cursor = body["next_cursor"]
                        if cursor is not None and not isinstance(cursor, str):
                            raise ValueError
                        cursors[path] = cursor
                    elif route == 1:
                        if body["event"]["id"] != event_id or not isinstance(body["ticket_types"], list):
                            raise ValueError
                    elif route == 2:
                        if body["order"]["id"] != orders[ordinal % len(orders)]:
                            raise ValueError
                    elif route == 6:
                        order = body["order"]
                        if (order["status"] != "pending"
                                or type(order["total_cents"]) is not int
                                or order["total_cents"] <= 0
                                or body["tickets"] != []):
                            raise ValueError
                except (ValueError, KeyError, TypeError):
                    error = "invalid_response_shape"
        except httpx.HTTPError as exc:
            error = f"transport_{type(exc).__name__}"
        elapsed = (time.perf_counter() - started) * 1000
        if measured:
            samples[route].append(elapsed)
            if status is not None:
                statuses[route][str(status)] += 1
            if error:
                errors[route][error] += 1
        return error

    async with AsyncExitStack() as stack:
        clients = [
            await stack.enter_async_context(httpx.AsyncClient(
                base_url=args.base_url or manifest["base_url"],
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
                timeout=args.timeout, trust_env=False, follow_redirects=False,
            ))
            for _ in range(args.clients)
        ]
        # Fail before any timing if a representative route has the wrong behavior.
        for route in range(len(ROUTES)):
            error = await perform(clients[0], {}, route, 0, False)
            if error:
                raise LoadError(f"Preflight failed for {ROUTES[route]}: {error}")
        report["metadata"]["preflight_passed"] = True

        async def warmup(client, index, deadline):
            cursors = {}
            ordinal = index
            while time.perf_counter() < deadline:
                route = ordinal % len(ROUTES)
                error = await perform(client, cursors, route, ordinal, False)
                if error:
                    raise LoadError(f"Warmup failed for {ROUTES[route]}: {error}")
                ordinal += 1

        warmup_deadline = time.perf_counter() + args.warmup_seconds
        await asyncio.gather(*(warmup(client, index, warmup_deadline)
                               for index, client in enumerate(clients)))
        # Each worker signals readiness before the shared start event is released.
        start_event = asyncio.Event()
        ready = asyncio.Queue()
        deadline = 0.0
        last_completion = 0.0

        async def worker(client):
            nonlocal last_completion
            cursors = {}
            ready.put_nowait(True)
            await start_event.wait()
            while time.perf_counter() < deadline:
                # Selection and admission have no await: globally round-robin,
                # and no request is admitted at or after the common deadline.
                route, ordinal = select()
                await perform(client, cursors, route, ordinal, True)
                last_completion = time.perf_counter()

        tasks = [asyncio.create_task(worker(client)) for client in clients]
        for _ in tasks:
            await ready.get()
        started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        started = time.perf_counter()
        deadline = started + args.duration
        start_event.set()
        await asyncio.gather(*tasks)
        finished = time.perf_counter()

    results = {}
    for route, name in enumerate(ROUTES):
        results[name] = summarize(samples[route], statuses[route], errors[route])
        results[name]["route"] = PATTERNS[route]
        results[name]["cursor_requests"] = cursor_requests[route]
    all_samples = [sample for group in samples for sample in group]
    all_statuses, all_errors = Counter(), Counter()
    for counter in statuses:
        all_statuses.update(counter)
    for counter in errors:
        all_errors.update(counter)
    report["routes"] = results
    report["aggregate"] = summarize(all_samples, all_statuses, all_errors)
    report["metadata"].update({
        "started_at": started_at, "admitted_requests": admitted,
        "completed_requests": len(all_samples),
        "elapsed_including_drain_seconds": finished - started,
        "drain_seconds": max(0.0, last_completion - deadline),
        "requests_per_admission_second": len(all_samples) / args.duration,
    })
    failed_routes = [
        name for name, result in results.items()
        if result["count"] == 0 or result["errors"]
        or result["elapsed_ms"]["p95"] > args.p95_threshold_ms
    ]
    report["passed"] = not failed_routes
    report["failed_routes"] = failed_routes
    return 0 if report["passed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default="/tmp/gatehouse-perf.json")
    parser.add_argument("--base-url", help="Override the manifest API origin")
    parser.add_argument("--output", required=True, help="Aggregate JSON output; never contains credentials")
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--duration", type=float, default=60, help="Admission window in seconds")
    parser.add_argument("--warmup-seconds", type=float, default=5)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--list-limit", type=int, choices=(0, 50, 100), default=0,
                        help="0 (default) omits limit for the spec workload; 50/100 are optional variants")
    parser.add_argument("--p95-threshold-ms", type=float, default=500)
    args = parser.parse_args()
    if (args.clients < 1 or not all(math.isfinite(value) and value > 0 for value in
            (args.duration, args.timeout, args.p95_threshold_ms))
            or not math.isfinite(args.warmup_seconds) or args.warmup_seconds < 0):
        parser.error("clients and timing values must be positive; warmup may be zero")
    output = Path(args.output).expanduser().absolute()
    manifest_path = Path(args.manifest).expanduser().absolute()
    if output.resolve() == manifest_path.resolve():
        parser.error("output must not overwrite the credential manifest")
    report = {
        "metadata": {
            "clients": args.clients, "admission_window_seconds": args.duration,
            "warmup_seconds": args.warmup_seconds, "timeout_seconds": args.timeout,
            "list_limit": args.list_limit or "server_default",
            "percentile_method": "nearest_rank", "p95_threshold_ms": args.p95_threshold_ms,
            "route_mix": "global round robin, equal admissions (+/- 1)",
            "latency_scope": "request through full response read and JSON validation; includes failures",
            "load_model": "closed loop; one in-flight request per persistent client",
            "writes": "positive-price quantity-1 pending orders, unique idempotency keys; not paid",
            "seed_counts": {}, "preflight_passed": False,
        },
        "routes": {}, "passed": False,
    }
    try:
        if stat.S_IMODE(manifest_path.stat().st_mode) != 0o600:
            raise LoadError("Credential manifest permissions must be 0600")
        manifest = json.loads(manifest_path.read_text())
        report["metadata"]["seed_counts"] = {
            key: manifest["counts"].get(key)
            for key in ("events", "paid_orders", "tickets", "ledger_entries")
        }
        exit_code = asyncio.run(run(args, manifest, report))
    except KeyboardInterrupt:
        report["failure"] = "interrupted"
        exit_code = 1
    except Exception as exc:
        report["failure"] = str(exc) if isinstance(exc, LoadError) else type(exc).__name__
        exit_code = 1
    try:
        save_report(output, report)
    except Exception as exc:
        print(f"Unable to save aggregate JSON ({type(exc).__name__})", file=sys.stderr)
        return 1
    for name, result in report["routes"].items():
        p95 = result["elapsed_ms"]["p95"]
        value = f"{p95:.2f}" if p95 is not None else "n/a"
        print(f"{name}: n={result['count']} p95_ms={value} errors={sum(result['errors'].values())}")
    print(f"{'PASS' if report['passed'] else 'FAIL'}: {output}")
    if "failure" in report:
        print(report["failure"], file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
