import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from cuny_tracker import db, main, scheduler
from cuny_tracker.models import CourseParams, waitlist_state
from cuny_tracker.scraper import ScrapeError, Scraper

DETAIL = (Path(__file__).parent / "fixtures/mth3020_detail.html").read_text()
COURSE = dict(class_number="39314", term="Fall Term", year=2026,
              institution="Baruch College", session="Regular Academic Session")


def session(html, status=200):
    return httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(status, text=html)
    ))


@pytest.mark.parametrize("failure", ["<form>Search</form>", DETAIL.replace("39314", "12345"), 503])
def test_bad_response_retries_with_fresh_session(failure):
    async def run():
        scraper = Scraper()
        async with session(str(failure), 503 if failure == 503 else 200) as bad, session(DETAIL) as good:
            scraper._bootstrap = AsyncMock(side_effect=[bad, good])
            details, _ = await scraper.lookup(CourseParams(**COURSE))
            assert details.course_number == "39314"
            assert scraper._bootstrap.await_count == 2

    asyncio.run(run())


def test_failed_poll_does_not_refresh_cache_or_report_healthy(monkeypatch):
    @asynccontextmanager
    async def connection():
        yield object()

    async def run():
        health = scheduler.PollHealth(15)
        scraper = Scraper()
        monkeypatch.setattr(main.app.state, "health", health, raising=False)
        monkeypatch.setattr(main.app.state, "scraper", scraper, raising=False)
        monkeypatch.setattr(db, "get_conn", connection)
        monkeypatch.setattr(db, "fetch_pollable_courses", AsyncMock(return_value=[dict(COURSE, id=1)]))
        monkeypatch.setattr(db, "update_course_cache", AsyncMock())
        monkeypatch.setattr(db, "fetch_subscriptions_for_course", AsyncMock(return_value=[]))
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
            assert (await api.get("/health")).status_code == 503
            async with session("session expired") as old, session("site down") as bad:
                scraper._bootstrap = AsyncMock(side_effect=[old, bad])
                await scheduler.poll_once(scraper, "http://test", health)
                assert (await api.get("/health")).status_code == 503
                response = await api.get("/status", params=COURSE)
                assert response.status_code == 502
                assert not response.json()["found"]
                assert scraper._bootstrap.await_count == 2
                db.update_course_cache.assert_not_awaited()

            async with session(DETAIL) as working:
                scraper._client = working
                await scheduler.poll_once(scraper, "http://test", health)
                db.update_course_cache.assert_awaited_once()
                assert (await api.get("/health")).status_code == 200
                health.last_completed -= 1801
                assert (await api.get("/health")).status_code == 503
                db.fetch_pollable_courses.return_value = []
                await scheduler.poll_once(scraper, "http://test", health)
                assert health.status() == "ok"
                db.fetch_pollable_courses.side_effect = RuntimeError("database unavailable")
                await scheduler.poll_once(scraper, "http://test", health)
                assert health.status() == "failed"

    asyncio.run(run())


def test_only_successful_opening_email_advances_subscription(monkeypatch):
    async def run():
        scraper = Scraper()
        async with session(DETAIL) as working:
            scraper._client = working
            subscribers = [
                dict(id=i, email="test@example.org", unsubscribe_token="test", last_status=state,
                     waitlist_full=full)
                for i, (state, full) in enumerate([
                    ("Open", False), (None, False), ("Closed", False), ("Closed", False),
                    ("Wait List", False), ("Closed", True),
                ])
            ]
            monkeypatch.setattr(db, "update_course_cache", AsyncMock())
            monkeypatch.setattr(db, "fetch_subscriptions_for_course", AsyncMock(return_value=subscribers))
            monkeypatch.setattr(db, "update_subscription", AsyncMock())
            monkeypatch.setattr(scheduler, "send_open_notification", AsyncMock(side_effect=[False, True]))
            monkeypatch.setattr(scheduler, "send_waitlist_notification", AsyncMock())
            assert not await scheduler._process_course(None, scraper, "http://test", dict(COURSE, id=1))
            assert scheduler.send_open_notification.await_count == 2
            scheduler.send_waitlist_notification.assert_not_awaited()
            calls = db.update_subscription.await_args_list
            assert [(call.args[1], call.kwargs["seat_notified"]) for call in calls] == [
                (1, False), (3, True), (4, False), (5, False)
            ]

    asyncio.run(run())


@pytest.mark.parametrize("status, capacity, used, expected", [
    ("Closed", "0", "0", "inactive"),
    ("Closed", "10", "10", "full"),
    ("Closed", "10", "9", None),
    ("Wait List", "10", "10", "full"),
    ("Wait List", "10", "9", "available"),
    ("Wait List", "10", "", None),
    ("Wait List", "10", "-1", None),
    ("Open", "10", "9", None),
])
def test_waitlist_availability(status, capacity, used, expected):
    assert waitlist_state(status, capacity, used) == expected


def test_lookup_rejects_mismatched_institution_and_session():
    async def run():
        scraper = Scraper()
        async with session(DETAIL) as s1:
            scraper._bootstrap = AsyncMock(return_value=s1)
            with pytest.raises(ScrapeError):
                await scraper.lookup(CourseParams(**{**COURSE, "institution": "Queens College"}))

        scraper = Scraper()
        async with session(DETAIL) as s1:
            scraper._bootstrap = AsyncMock(return_value=s1)
            with pytest.raises(ScrapeError):
                await scraper.lookup(CourseParams(**{**COURSE, "session": "Winter"}))

        grad_html = DETAIL.replace("Main - Baruch College", "Main - The Graduate Center")
        scraper = Scraper()
        async with session(grad_html) as s1, session(grad_html) as s2:
            scraper._bootstrap = AsyncMock(side_effect=[s1, s2])
            details, _ = await scraper.lookup(CourseParams(**{**COURSE, "institution": "Graduate Center"}))
            assert details.course_number == "39314"
            with pytest.raises(ScrapeError):
                await scraper.lookup(CourseParams(**{**COURSE, "institution": "Baruch College"}))

    asyncio.run(run())


def test_same_class_number_refreshes_session_to_avoid_stale_cache():
    async def run():
        scraper = Scraper()
        async with session(DETAIL) as first, session("<form>Search</form>") as second:
            scraper._bootstrap = AsyncMock(side_effect=[first, second])
            details, _ = await scraper.lookup(CourseParams(**COURSE))
            assert details.course_number == "39314"
            with pytest.raises(ScrapeError):
                await scraper.lookup(CourseParams(**{**COURSE, "term": "Spring Term", "year": 2027}))
            assert scraper._bootstrap.await_count == 2

        scraper = Scraper()
        async with session(DETAIL) as first, session("<form>Search</form>") as second:
            scraper._bootstrap = AsyncMock(side_effect=[first, second])
            with pytest.raises(ScrapeError):
                await scraper.lookup(CourseParams(**{**COURSE, "institution": "Queens College"}))
            with pytest.raises(ScrapeError):
                await scraper.lookup(CourseParams(**{**COURSE, "term": "Spring Term", "year": 2027}))
            assert scraper._bootstrap.await_count == 2

    asyncio.run(run())
