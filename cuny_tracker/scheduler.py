from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic

from . import db
from .emailer import send_open_notification, send_waitlist_notification
from .models import CourseParams, ParamError, course_summary, opened_up
from .scraper import ScrapeError, Scraper

log = logging.getLogger("cuny_tracker.scheduler")

STARTUP_GRACE_SECONDS = 10 * 60


@dataclass
class PollHealth:
    interval_minutes: int
    started_at: float = field(default_factory=monotonic, init=False)
    last_completed: float | None = None
    result: str = "starting"

    def record(self, result: str) -> None:
        self.last_completed = monotonic()
        self.result = result

    def status(self) -> str:
        if self.last_completed is None:
            if monotonic() - self.started_at >= STARTUP_GRACE_SECONDS:
                return "startup_timeout"
            return "starting"
        if monotonic() - self.last_completed > 2 * self.interval_minutes * 60:
            return "stale"
        return self.result


def _params_from_row(row: dict) -> CourseParams:
    return CourseParams(
        class_number=row["class_number"],
        term=row["term"],
        year=row["year"],
        session=row["session"],
        institution=row["institution"],
    )


async def _process_course(
    conn, scraper: Scraper, base_url: str, course: dict, position: int = 1
) -> bool:
    course_id = course["id"]
    label = f"#{course['class_number']} @ {course['institution']}"

    params = _params_from_row(course)
    details, availability = await scraper.lookup(params, poll_position=position)
    new_status = availability.status
    await db.update_course_cache(conn, course_id, details, availability)

    course_view = course_summary(params, details, availability)
    subscribers = await db.fetch_subscriptions_for_course(conn, course_id)
    waitlist = availability.waitlist
    has_waitlist = availability.has_waitlist
    success = True
    for sub in subscribers:
        old_status = sub["last_status"]
        was_full = sub["waitlist_full"]
        full = was_full if waitlist is None else waitlist == "full"
        waitlist_only = has_waitlist or was_full or old_status == "Wait List"
        seat_open = not waitlist_only and opened_up(old_status, new_status)
        waitlist_open = was_full and waitlist == "available"
        if seat_open or waitlist_open:
            unsubscribe_url = f"{base_url}/unsubscribe?token={sub['unsubscribe_token']}"
            send = send_open_notification if seat_open else send_waitlist_notification
            kind = "opening" if seat_open else "waitlist"
            if not await send(course_view, sub["email"], unsubscribe_url):
                success = False
                log.warning("Failed to send %s alert for %s. Will retry.", kind, label)
                continue
            log.info("Sent %s alert for %s.", kind, label)
        if old_status != new_status or full != was_full:
            await db.update_subscription(
                conn, sub["id"], new_status, waitlist_full=full, seat_notified=seat_open
            )
    return success


def write_poll_report(path: Path, courses: list[dict], errors: dict[int, str], interval: int) -> None:
    try:
        previous = json.loads(path.read_text())["failures"]
    except FileNotFoundError:
        previous = {}
    except (ValueError, KeyError, TypeError):
        log.warning("Resetting unreadable class monitoring report")
        previous = {}
    failures = {}
    for course in courses:
        key = str(course["id"])
        if course["id"] not in errors:
            continue
        failures[key] = {
            "label": (f"#{course['class_number']} at {course['institution']}, "
                      f"{course['term']} {course['year']}, {course['session']}"),
            "reason": errors[course["id"]],
            "subscriptions": course["subscription_count"],
            "streak": previous.get(key, {}).get("streak", 0) + 1,
        }
    report = {
        "interval": interval,
        "active": [str(c["id"]) for c in courses],
        "failures": failures,
    }
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(report))
    temp.replace(path)


async def poll_once(scraper: Scraper, base_url: str, health: PollHealth) -> None:
    errors = {}
    try:
        async with db.get_conn() as conn:
            courses = await db.fetch_pollable_courses(conn)
            for position, course in enumerate(courses, start=1):
                course_id = course["id"]
                try:
                    if not await _process_course(conn, scraper, base_url, course, position):
                        errors[course_id] = "Opening email failed"
                except (ScrapeError, ParamError) as exc:
                    errors[course_id] = str(exc)
                    log.warning("Could not refresh #%s @ %s: %s",
                                course["class_number"], course["institution"], exc)
                except Exception:
                    errors[course_id] = "Unexpected polling error"
                    log.exception("Unexpected error polling course id=%s", course_id)
    except db.DBNotConfigured:
        health.record("unconfigured")
        log.warning("DATABASE_URL not set. Poll skipped.")
        return
    except Exception:
        health.record("failed")
        log.exception("Poll cycle failed.")
        return

    failed = len(errors)
    result = "ok"
    if failed:
        result = "failed" if failed * 2 >= len(courses) else "degraded"
    health.record(result)
    log.info("Poll complete: %d classes, %d failed.", len(courses), failed)
    if path := os.getenv("POLL_REPORT_PATH"):
        try:
            write_poll_report(Path(path), courses, errors, health.interval_minutes)
        except Exception:
            log.exception("Could not save class monitoring report")
