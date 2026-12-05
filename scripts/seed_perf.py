#!/usr/bin/env python3
"""Seed the N1 dataset through HTTP only; keep credentials in a private manifest."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import httpx


EVENTS = 100
ORDERS_PER_EVENT = 50
PRICE_CENTS = 1000
INVENTORY_PER_EVENT = 1_000_000


class SeedError(Exception):
    """A deliberately credential-free diagnostic."""


def save_manifest(path, data):
    """Atomically replace only with mode-0600 data, including after interruptions."""
    fd, temporary = tempfile.mkstemp(prefix=".gatehouse-perf-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


async def request(client, method, path, status, **kwargs):
    try:
        response = await client.request(method, path, **kwargs)
    except httpx.HTTPError as exc:
        raise SeedError(f"HTTP transport failure ({type(exc).__name__})") from None
    if response.status_code != status:
        raise SeedError(f"{method} seed operation: expected {status}, got {response.status_code}")
    try:
        body = response.json()
    except ValueError:
        raise SeedError("Seed operation returned invalid JSON") from None
    if not isinstance(body, dict):
        raise SeedError("Seed operation returned an invalid object")
    return body


async def walk(client, path, params=None):
    count = 0
    cursors = set()
    query = {"limit": 100, **(params or {})}
    while True:
        body = await request(client, "GET", path, 200, params=query)
        if not isinstance(body.get("items"), list) or "next_cursor" not in body:
            raise SeedError("Verification list returned an invalid shape")
        count += len(body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            return count, body
        if not isinstance(cursor, str) or cursor in cursors:
            raise SeedError("Verification list returned a repeated or invalid cursor")
        cursors.add(cursor)
        query["cursor"] = cursor


async def seed(args):
    manifest_path = Path(args.manifest).expanduser().absolute()
    repo = Path(__file__).resolve().parents[1]
    if manifest_path.resolve().is_relative_to(repo):
        raise SeedError("The credential manifest must be outside the repository")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    # Refuse to overwrite a previous run's only credential. No symlink following.
    fd = os.open(manifest_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    suffix = secrets.token_hex(10)
    manifest = {
        "version": 1,
        "base_url": args.base_url.rstrip("/"),
        "seed_complete": False,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "events": [],
        "counts": {},
        "price_cents": PRICE_CENTS,
        "inventory_per_event": INVENTORY_PER_EVENT,
    }
    save_manifest(manifest_path, manifest)
    limits = httpx.Limits(max_connections=args.concurrency,
                          max_keepalive_connections=args.concurrency)
    async with httpx.AsyncClient(base_url=manifest["base_url"], timeout=60,
                                 limits=limits, trust_env=False) as client:
        registration = await request(
            client, "POST", "/api/auth/register", 201,
            json={"name": "Performance Owner", "email": f"perf-{suffix}@example.com",
                  "password": secrets.token_urlsafe(32)},
        )
        manifest["token"] = registration["token"]
        manifest["user_id"] = registration["user"]["id"]
        save_manifest(manifest_path, manifest)
        client.headers["Authorization"] = f"Bearer {manifest['token']}"
        org = (await request(
            client, "POST", "/api/orgs", 201,
            json={"name": f"Performance {suffix}", "slug": f"perf-{suffix}"},
        ))["org"]
        manifest["org_id"], manifest["org_slug"] = org["id"], org["slug"]
        save_manifest(manifest_path, manifest)
        start = datetime.now(timezone.utc) + timedelta(days=30)
        semaphore = asyncio.Semaphore(args.concurrency)

        async def create_event(index):
            async with semaphore:
                root = f"/api/orgs/{org['id']}/events"
                event = (await request(
                    client, "POST", root, 201,
                    json={"title": f"Performance event {index:03d}",
                          "description": "HTTP-seeded N1 dataset", "timezone": "UTC",
                          "starts_at_local": start.strftime("%Y-%m-%dT%H:%M"),
                          "ends_at_local": (start + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")},
                ))["event"]
                path = f"{root}/{event['id']}"
                ticket_type = (await request(
                    client, "POST", f"{path}/ticket-types", 201,
                    json={"name": "General admission", "price_cents": PRICE_CENTS,
                          "quantity": INVENTORY_PER_EVENT, "max_per_order": 10},
                ))["ticket_type"]
                await request(client, "POST", f"{path}/publish", 200)
                item = {"id": event["id"], "ticket_type_id": ticket_type["id"], "order_ids": []}
                manifest["events"].append(item)
                save_manifest(manifest_path, manifest)

        await asyncio.gather(*(create_event(index) for index in range(EVENTS)))
        completed = 0
        jobs = asyncio.Queue()
        for _ in range(ORDERS_PER_EVENT):
            for event in manifest["events"]:
                jobs.put_nowait(event)

        async def buy():
            nonlocal completed
            while not jobs.empty():
                event = jobs.get_nowait()
                created = await request(
                    client, "POST", f"/api/events/{event['id']}/orders", 201,
                    headers={"Idempotency-Key": secrets.token_hex(24)},
                    json={"items": [{"ticket_type_id": event["ticket_type_id"], "quantity": 2}]},
                )
                order_id = created["order"]["id"]
                paid = await request(
                    client, "POST", f"/api/orders/{order_id}/pay", 200,
                    json={"card_number": "4242424242424242"},
                )
                if (paid["order"]["status"] != "paid"
                        or paid["order"]["total_cents"] != 2 * PRICE_CENTS
                        or len(paid["tickets"]) != 2):
                    raise SeedError("Paid order did not satisfy the seed invariant")
                event["order_ids"].append(order_id)
                completed += 1
                if completed % 1000 == 0:
                    manifest["counts"]["paid_orders_completed"] = completed
                    save_manifest(manifest_path, manifest)
                    print(f"Seeded {completed}/5000 create/pay pairs", flush=True)

        await asyncio.gather(*(buy() for _ in range(args.concurrency)))
        save_manifest(manifest_path, manifest)
        event_count, _ = await walk(client, "/api/events", {"org": org["slug"]})
        order_count, _ = await walk(client, f"/api/orgs/{org['id']}/orders")
        ticket_count, _ = await walk(client, "/api/me/tickets")
        ledger_count, ledger = await walk(client, f"/api/orgs/{org['id']}/ledger")
        expected_gross = EVENTS * ORDERS_PER_EVENT * 2 * PRICE_CENTS
        summary = ledger.get("summary", {})
        if ((event_count, order_count, ticket_count, ledger_count) != (100, 5000, 10000, 5000)
                or summary.get("gross_cents") != expected_gross
                or summary.get("net_cents") != expected_gross
                or summary.get("refunded_cents") != 0):
            raise SeedError("API page-walk counts or ledger summary failed verification")
        manifest["counts"] = {"events": event_count, "paid_orders": order_count,
                              "tickets": ticket_count, "ledger_entries": ledger_count}
        manifest["ledger_summary"] = summary
        manifest["seed_complete"] = True
        save_manifest(manifest_path, manifest)
        print("Verified: 100 events, 5000 paid orders, 10000 tickets, 5000 ledger entries.")
        print(f"Private manifest: {manifest_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get("BASE_URL", "http://localhost:8080"))
    parser.add_argument("--manifest", default="/tmp/gatehouse-perf.json")
    parser.add_argument("--concurrency", type=int, default=8, choices=range(1, 33), metavar="1..32")
    args = parser.parse_args()
    try:
        asyncio.run(seed(args))
    except KeyboardInterrupt:
        print("Seed interrupted; partial dataset retained.", file=sys.stderr)
        return 1
    except Exception as exc:
        message = str(exc) if isinstance(exc, SeedError) else type(exc).__name__
        print(f"Seed failed: {message}. Partial dataset retained; no automatic retry.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
