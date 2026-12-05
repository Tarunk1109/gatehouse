"""Durable leased outbox delivery; network I/O never holds a transaction.

Each process runs `DELIVERY_THREADS` delivery threads (app/worker/loop.py), apart
from the sweeper. A webhook has at most one delivery in flight across all
processes, so one hanging endpoint occupies at most one thread at a time.
"""
import asyncio
import anyio
import hashlib
import hmac
import json
import logging
import uuid
import httpx
from app.core.db import engine, one, execute, scalar
from app.settings import settings
from app.webhooks.ssrf import resolve

# HTTPX INFO records include full callback URLs, which may contain credentials.
logging.getLogger("httpx").setLevel(logging.WARNING)

DELIVERY_THREADS = 3


def tick() -> bool:
    """Lease and send one due delivery. False when nothing was due."""
    token = uuid.uuid4()
    with engine.begin() as db:
        # Locking the webhook row too (SKIP LOCKED) stops two threads leasing two
        # deliveries of one webhook at the same moment; the NOT EXISTS covers leases
        # already committed.
        row = one(db, "SELECT d.*,w.url,w.secret FROM webhook_deliveries d JOIN webhooks w ON w.id=d.webhook_id"
                      " WHERE d.state='pending' AND d.next_attempt_at<=now() AND (d.locked_until IS NULL OR d.locked_until<now())"
                      " AND NOT EXISTS (SELECT 1 FROM webhook_deliveries x WHERE x.webhook_id=d.webhook_id AND x.locked_until>now())"
                      " ORDER BY d.next_attempt_at FOR NO KEY UPDATE OF d, w SKIP LOCKED LIMIT 1")
        if row is None:
            return False
        execute(db, "UPDATE webhook_deliveries SET locked_until=now()+interval '15 seconds', lease_token=:token WHERE id=:id", id=row['id'], token=token)
        timestamp = str(int(scalar(db, 'SELECT extract(epoch FROM now())')))
    body = json.dumps(row['payload'], separators=(',', ':'), ensure_ascii=False).encode()
    signature = hmac.new(row['secret'].encode(), timestamp.encode()+b'.'+body, hashlib.sha256).hexdigest()
    status = None
    try:
        status = asyncio.run(send(row['url'], body, timestamp, signature))
    except Exception:
        pass  # Never persist exception strings: they may contain URLs or secrets.
    with engine.begin() as db:
        current = one(db, 'SELECT * FROM webhook_deliveries WHERE id=:id AND lease_token=:token FOR NO KEY UPDATE', id=row['id'], token=token)
        if current is None:
            return True
        attempt = current['attempts']+1
        state = 'delivered' if status is not None and 200<=status<300 else ('failed' if attempt>=5 else 'pending')
        execute(db, 'INSERT INTO webhook_attempts (delivery_id,webhook_id,status_code) VALUES (:id,:wid,:status)', id=row['id'], wid=row['webhook_id'], status=status)
        execute(db, "UPDATE webhook_deliveries SET attempts=:attempt,state=:state,locked_until=NULL,lease_token=NULL,next_attempt_at=now()+(:delay * interval '1 second') WHERE id=:id", attempt=attempt, state=state, delay=settings.webhook_retry_base_seconds*2**(attempt-1), id=row['id'])
    return True


async def send(url, body, timestamp, signature):
    # Absolute deadline includes DNS, connecting, TLS and reading response headers.
    with anyio.fail_after(5):
        target, ip = await anyio.to_thread.run_sync(lambda: resolve(url, delivery=True), abandon_on_cancel=True)
        host = target.hostname
        authority = ('['+host+']') if ':' in host else host
        if target.port is not None:
            authority += ':'+str(target.port)
        destination = target.url.copy_with(host=ip)
        async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client:
            request = client.build_request('POST', destination, content=body, headers={'Host':authority,'Content-Type':'application/json','X-Gatehouse-Timestamp':timestamp,'X-Gatehouse-Signature':'sha256='+signature})
            request.extensions['sni_hostname'] = host
            response = await client.send(request, stream=True)
            status = response.status_code
            await response.aclose()
            return status
