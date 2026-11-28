"""Standalone background worker process (production):

    python -m app.worker            # WORKER_THREADS threads in this process

Run as many processes / containers as needed; they share the database job queue.
"""
from __future__ import annotations

import logging
import signal
import threading

from app.core.config import settings
from app.db import init_db
from app.jobs import start_workers

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
for _noisy in ("httpx", "httpcore", "urllib3", "pinecone"):  # request URLs can carry secrets; keep them out of logs
    logging.getLogger(_noisy).setLevel(logging.WARNING)


def main() -> None:
    init_db()
    stop = start_workers(settings.worker_threads)
    done = threading.Event()

    def shutdown(*_):
        logging.getLogger("worker").info("Shutting down…")
        stop.set()
        done.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    while not done.wait(1):
        pass


if __name__ == "__main__":
    main()
