from __future__ import annotations

import logging
import json
import time
import threading
from dataclasses import replace

from .config import load_settings
from .db import claim_next, complete, event, fail, heartbeat, init_db, progress
from .jobs import execute


def main() -> int:
    init_db()
    next_storage_check = 0
    next_monitor = 0
    while True:
        job = claim_next()
        if not job:
            if time.monotonic() >= next_storage_check:
                from . import shared_storage
                try:
                    shared_storage.sync()
                except Exception as exc:
                    logging.warning("Shared storage binding pending: %s", exc)
                next_storage_check = time.monotonic() + 60
            if time.time() >= next_monitor:
                next_monitor = time.time()+30
                try:
                    from .provider import get_provider
                    from .monitoring import schedule
                    schedule(get_provider(load_settings()))
                except Exception:
                    # The next tick retries; never interrupt the durable worker.
                    pass
            time.sleep(1.5)
            continue
        job_id = job["id"]
        action = job["action"]
        try:
            # Load operator-editable RDMA settings for every job so API and durable
            # worker processes converge without requiring a service restart.
            settings = load_settings()
            event(job_id, f"Starting {action}")
            progress(job_id, "Starting operation", 0, 1)
            stop = threading.Event()
            def renew():
                while not stop.wait(30):
                    heartbeat(job_id, 180)
            heartbeat(job_id, 180)
            lease = threading.Thread(target=renew, daemon=True)
            lease.start()
            try:
                frozen = (job.get("payload") or {}).get("settings", {})
                if frozen:
                    settings = replace(settings, **frozen)
                result = execute(settings, action, job.get("payload") or {}, job_id)
                complete(job_id, result)
            finally:
                stop.set()
                lease.join(timeout=2)
        except Exception as exc:
            # Never expose Python tracebacks or environment content through the API record.
            try:
                detail = json.loads(str(exc))
                message = json.dumps(detail)[:4000]
            except Exception:
                message = str(exc)[:4000]
            fail(job_id, message)
        time.sleep(0.2)


if __name__ == "__main__":
    raise SystemExit(main())
