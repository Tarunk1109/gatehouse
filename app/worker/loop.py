"""Background worker: one daemon thread per uvicorn process.

All shared state lives in Postgres (row leases, SKIP LOCKED), so running one
loop in each of several processes is safe.
"""
import logging
import threading
import time

from app.webhooks import delivery
from app.worker import sweeper

log = logging.getLogger("gatehouse.worker")

# (task, interval in seconds)
TASKS = (
    (sweeper.tick, 0.25),
    (delivery.tick, 0.25),
    (sweeper.cleanup, 3600.0),
)
_IDLE = 0.25


def _run(stop: threading.Event) -> None:
    due = [0.0] * len(TASKS)
    while not stop.is_set():
        now = time.monotonic()
        for i, (task, interval) in enumerate(TASKS):
            if now >= due[i]:
                try:
                    task()
                except Exception as exc:  # noqa: BLE001 - keep the loop alive
                    log.error("worker task %s failed: %s", task.__qualname__, type(exc).__name__)
                due[i] = time.monotonic() + interval
        stop.wait(_IDLE)


def start() -> threading.Event:
    stop = threading.Event()
    threading.Thread(target=_run, args=(stop,), name="gatehouse-worker", daemon=True).start()
    return stop
