"""Background workers: per uvicorn process, one sweeper thread plus
`delivery.DELIVERY_THREADS` webhook delivery threads.

Delivery runs apart from the sweeper, so a slow webhook endpoint never delays
order expiry or waitlist promotion. All shared state lives in Postgres (row
leases, SKIP LOCKED), so running these threads in several processes is safe.
"""
import logging
import threading
import time

from app.webhooks import delivery
from app.worker import sweeper

log = logging.getLogger("gatehouse.worker")

# (task, interval in seconds)
SWEEPER_TASKS = (
    (sweeper.tick, 0.25),
    (sweeper.cleanup, 3600.0),
)
_IDLE = 0.25


def _run_sweeper(stop: threading.Event) -> None:
    due = [0.0] * len(SWEEPER_TASKS)
    while not stop.is_set():
        now = time.monotonic()
        for i, (task, interval) in enumerate(SWEEPER_TASKS):
            if now >= due[i]:
                try:
                    task()
                except Exception as exc:  # noqa: BLE001 - keep the loop alive
                    log.error("worker task %s failed: %s", task.__qualname__, type(exc).__name__)
                due[i] = time.monotonic() + interval
        stop.wait(_IDLE)


def _run_delivery(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            busy = delivery.tick()
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            log.error("worker task delivery.tick failed: %s", type(exc).__name__)
            busy = False
        if not busy:
            stop.wait(_IDLE)


def start() -> threading.Event:
    stop = threading.Event()
    threading.Thread(target=_run_sweeper, args=(stop,), name="gatehouse-sweeper", daemon=True).start()
    for n in range(delivery.DELIVERY_THREADS):
        threading.Thread(target=_run_delivery, args=(stop,), name=f"gatehouse-delivery-{n}",
                         daemon=True).start()
    return stop
