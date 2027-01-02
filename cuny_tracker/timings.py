from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from time import monotonic

import httpx

log = logging.getLogger(__name__)


@contextmanager
def record_timings():
    report = os.getenv("POLL_REPORT_PATH")
    if not report:
        yield
        return

    path = Path(report).parent / "cuny-timings.jsonl"
    try:
        handler = TimedRotatingFileHandler(path, when="midnight", utc=True, backupCount=14)
    except OSError:
        log.warning("Could not open timing report. Using application logs.")
        yield
        return
    previous_level, propagate = log.level, log.propagate
    log.setLevel(logging.INFO)
    log.propagate = False
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)
        handler.close()
        log.propagate = propagate
        log.setLevel(previous_level)


@dataclass
class LookupTiming:
    poll_position: int | None
    wait_ms: float | None
    attempt: int = 1

    async def request(
        self, client: httpx.AsyncClient, method: str, url: str, **kwargs
    ) -> httpx.Response:
        timestamp = datetime.now(timezone.utc)
        status = error = None
        start = monotonic()
        try:
            response = await client.request(method, url, **kwargs)
            status = response.status_code
            return response.raise_for_status()
        except (Exception, asyncio.CancelledError) as exc:
            error = type(exc).__name__
            raise
        finally:
            elapsed_ms = round((monotonic() - start) * 1000, 2)
            log.info(json.dumps({
                "started": timestamp.isoformat(timespec="milliseconds"),
                "method": method,
                "poll_position": self.poll_position,
                "attempt": self.attempt,
                "wait_ms": self.wait_ms,
                "elapsed_ms": elapsed_ms,
                "status": status,
                "error": error,
            }))
            # Only the first request in a lookup waited for the session.
            self.wait_ms = None
