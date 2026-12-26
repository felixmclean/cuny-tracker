from __future__ import annotations

import logging
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from apscheduler.events import EVENT_JOB_ERROR
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, field_validator

from . import db
from .config import get_settings
from .constants import INSTITUTIONS, SESSIONS, TERMS
from .emailer import alert_description, send_confirmation
from .models import (
    CourseAvailabilities,
    CourseDetails,
    CourseParams,
    ParamError,
)
from .scheduler import PollHealth, poll_once
from .scraper import ScrapeError, Scraper

log = logging.getLogger("cuny_tracker")

_BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(_BASE_DIR / "templates"))

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_UNREACHABLE = "Invalid class number"

# Hand-maintained. Bump these when the term you want pre-selected rolls over.
DEFAULT_TERM = "Spring Term"
DEFAULT_YEAR = 2027


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    _configure_logging(settings.log_level)
    log.info("Starting CUNY Tracker (poll every %d min).", settings.poll_interval_minutes)

    app.state.scraper = Scraper(timeout_seconds=settings.http_timeout_seconds)

    if settings.db_configured:
        try:
            await db.init_db()
        except Exception as exc:
            log.error("Could not initialize database (continuing): %s", exc)
    else:
        log.warning("DATABASE_URL not set — subscriptions are disabled until it is.")

    app.state.health = PollHealth(settings.poll_interval_minutes)
    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_listener(
        lambda e: log.error("Scheduled job error: %s", e.exception), EVENT_JOB_ERROR
    )
    scheduler.add_job(
        poll_once,
        trigger="interval",
        minutes=settings.poll_interval_minutes,
        args=[app.state.scraper, settings.base_url, app.state.health],
        id="poll",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
        next_run_time=datetime.now(timezone.utc) + timedelta(seconds=10),
    )
    scheduler.start()
    app.state.scheduler = scheduler

    try:
        yield
    finally:
        log.info("Shutting down.")
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            pass
        await app.state.scraper.close()


app = FastAPI(title="CUNY Tracker", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(_BASE_DIR / "static")), name="static")


def _status_dict(params: CourseParams, details: CourseDetails, avail: CourseAvailabilities) -> dict:
    return {
        "class_number": params.class_number,
        "institution": params.institution,
        "term": params.term,
        "year": params.year,
        "session": params.session,
        "course_name": details.course_name,
        "course_title": details.course_title,
        "course_number": details.course_number,
        "instructor": details.instructor,
        "days_and_times": details.days_and_times,
        "room": details.room,
        "status": avail.status,
    }


class SubscribeRequest(BaseModel):
    class_number: str
    institution: str
    term: str
    year: int
    session: str = "Regular Academic Session"
    email: str

    @field_validator("institution")
    @classmethod
    def _institution(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Select an institution")
        return v

    @field_validator("class_number")
    @classmethod
    def _digits(cls, v: str) -> str:
        v = v.strip()
        if not v.isdigit():
            raise ValueError("Invalid class number")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip().lower()
        if not _EMAIL_RE.match(v):
            raise ValueError("Invalid email address")
        return v


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "institutions": INSTITUTIONS,
            "terms": TERMS,
            "sessions": SESSIONS,
            "default_term": DEFAULT_TERM,
            "default_year": DEFAULT_YEAR,
            "year_options": [DEFAULT_YEAR, DEFAULT_YEAR + 1],
        },
    )


@app.get("/health")
async def health(request: Request):
    state = request.app.state.health.status()
    return JSONResponse(
        {"status": state},
        status_code=200 if state in ("ok", "degraded") else 503,
        headers={"Cache-Control": "no-store"},
    )


@app.get("/status")
async def status(
    request: Request,
    class_number: str = Query(...),
    institution: str = Query(...),
    term: str = Query(...),
    year: int = Query(...),
    session: str = Query("Regular Academic Session"),
):
    if not institution.strip():
        return JSONResponse({"ok": False, "found": False, "error": "Select an institution"}, status_code=400)
    try:
        params = CourseParams(class_number, term, year, session, institution)
    except ParamError as exc:
        return JSONResponse({"ok": False, "found": False, "error": str(exc)}, status_code=400)

    scraper: Scraper = request.app.state.scraper
    try:
        details, avail = await scraper.lookup(params)
    except ScrapeError as exc:
        log.warning("Status lookup scrape failed: %s", exc)
        return JSONResponse(
            {"ok": False, "found": False, "error": _UNREACHABLE}, status_code=502
        )

    return {"ok": True, "found": True, **_status_dict(params, details, avail)}


class ConfirmationFailed(Exception):
    pass


@app.post("/subscribe")
async def subscribe(request: Request, payload: SubscribeRequest):
    settings = get_settings()
    if not settings.db_configured:
        return JSONResponse(
            {"ok": False, "error": "Something went wrong"},
            status_code=503,
        )

    try:
        params = CourseParams(
            payload.class_number, payload.term, payload.year, payload.session, payload.institution
        )
    except ParamError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    if (params.term, params.year) == ("Fall Term", 2026):
        return JSONResponse(
            {"ok": False, "error": _UNREACHABLE},
            status_code=400,
        )

    scraper: Scraper = request.app.state.scraper
    try:
        details, avail = await scraper.lookup(params)
    except ScrapeError:
        return JSONResponse({"ok": False, "error": _UNREACHABLE}, status_code=502)

    token = secrets.token_urlsafe(32)
    try:
        async with db.get_conn() as conn, conn.transaction():
            course_id = await db.ensure_course(conn, params, details, avail)
            subscription_id = await db.insert_subscription(
                conn, course_id, payload.email, token, avail
            )
            if subscription_id is not None:
                course = _status_dict(params, details, avail)
                course["waitlist_full"] = avail.waitlist == "full"
                unsubscribe_url = f"{settings.base_url}/unsubscribe?token={token}"
                if not await send_confirmation(course, payload.email, unsubscribe_url):
                    raise ConfirmationFailed
                await db.record_subscription(conn, subscription_id)
    except ConfirmationFailed:
        return JSONResponse(
            {"ok": False, "error": "We couldn't send your confirmation email. "
                                   "Tracking hasn't started. Please try again."},
            status_code=503,
        )
    except Exception as exc:
        log.error("Subscription failed: %s", exc)
        return JSONResponse(
            {"ok": False, "error": "Something went wrong"},
            status_code=500,
        )

    full_name = f"{details.course_name} {details.course_title}".strip()
    label = f"{full_name} - {params.class_number}"

    if subscription_id is None:
        return {
            "ok": True,
            "already": True,
            "message": f"You're already tracking {label}.\n"
                       f"{alert_description(avail.waitlist == 'full')}",
            "status": avail.status,
        }

    message = f"You're now tracking {label}.\nCheck your inbox for a confirmation email."
    return {"ok": True, "already": False, "message": message, "status": avail.status, "emailed": True}


async def _do_unsubscribe(token: str) -> dict | None:
    if not token:
        return None
    try:
        async with db.get_conn() as conn:
            return await db.delete_subscription_by_token(conn, token)
    except Exception as exc:
        log.error("Unsubscribe error: %s", exc)
        return None


@app.get("/unsubscribe", response_class=HTMLResponse)
async def unsubscribe_page(request: Request, token: str = Query("")):
    removed = await _do_unsubscribe(token)
    return templates.TemplateResponse(
        request, "unsubscribe.html", {"removed": removed}, status_code=200 if removed else 404
    )


@app.post("/unsubscribe")
async def unsubscribe_oneclick(token: str = Query("")):
    removed = await _do_unsubscribe(token)
    return {"ok": removed is not None}
