from __future__ import annotations

import logging
from dataclasses import dataclass
from time import monotonic

from . import db
from .emailer import send_open_notification
from .models import CourseParams, ParamError, opened_up
from .scraper import ScrapeError, Scraper

log = logging.getLogger("cuny_tracker.scheduler")


@dataclass
class PollHealth:
    interval_minutes: int
    last_completed: float | None = None
    result: str = "starting"

    def record(self, result: str) -> None:
        self.last_completed = monotonic()
        self.result = result

    def status(self) -> str:
        if self.last_completed is None:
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


async def _process_course(conn, scraper: Scraper, base_url: str, course: dict) -> bool:
    course_id = course["id"]
    label = f"#{course['class_number']} @ {course['institution']}"

    try:
        params = _params_from_row(course)
    except ParamError as exc:
        log.error("Skipping course %s: bad stored params (%s).", label, exc)
        return False

    try:
        details, availability = await scraper.lookup(params)
    except ScrapeError as exc:
        log.warning("Could not refresh %s: %s", label, exc)
        return False

    new_status = availability.status

    try:
        await db.update_course_cache(conn, course_id, details, availability)
    except Exception as exc:
        log.error("Failed to update cache for %s: %s", label, exc)
        return False

    course_view = {**course}
    course_view.update(
        course_name=details.course_name,
        course_title=details.course_title,
        instructor=details.instructor,
        days_and_times=details.days_and_times,
        room=details.room,
        meeting_dates=details.meeting_dates,
        status=new_status,
        available_seats=availability.available_seats,
    )

    try:
        subscribers = await db.fetch_subscriptions_for_course(conn, course_id)
    except Exception as exc:
        log.error("Failed to load subscribers for %s: %s", label, exc)
        return False

    success = True
    for sub in subscribers:
        old_status = sub["last_status"]
        if opened_up(old_status, new_status):
            unsubscribe_url = f"{base_url}/unsubscribe?token={sub['unsubscribe_token']}"
            sent = await send_open_notification(course_view, sub["email"], unsubscribe_url)
            if sent:
                await db.update_subscription(conn, sub["id"], new_status, notified=True)
                log.info("Sent opening alert for %s.", label)
            else:
                success = False
                log.warning("Opening alert failed for %s. Will retry.", label)
        elif old_status != new_status:
            await db.update_subscription(conn, sub["id"], new_status)
    return success


async def poll_once(scraper: Scraper, base_url: str, health: PollHealth) -> None:
    failed = 0
    try:
        async with db.get_conn() as conn:
            courses = await db.fetch_pollable_courses(conn)
            for course in courses:
                try:
                    if not await _process_course(conn, scraper, base_url, course):
                        failed += 1
                except Exception:
                    failed += 1
                    log.exception("Unexpected error polling course id=%s", course.get("id"))
    except db.DBNotConfigured:
        health.record("unconfigured")
        log.warning("DATABASE_URL not set. Poll skipped.")
        return
    except Exception:
        health.record("failed")
        log.exception("Poll cycle failed.")
        return

    result = "ok"
    if failed:
        result = "failed" if failed * 2 >= len(courses) else "degraded"
    health.record(result)
    log.info("Poll complete: %d classes, %d failed.", len(courses), failed)
