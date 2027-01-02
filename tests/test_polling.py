import asyncio
import json
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from cuny_tracker import db, main, scheduler
from cuny_tracker.models import CourseParams, waitlist_state
from cuny_tracker.scraper import ScrapeError, Scraper
from cuny_tracker.timings import record_timings

pytestmark = pytest.mark.anyio

DETAIL = (Path(__file__).parent / "fixtures/mth3020_detail.html").read_text()
COURSE = dict(class_number="39314", term="Fall Term", year=2026,
              institution="Baruch College", session="Regular Academic Session")


def session(html, status=200):
    return httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(status, text=html)
    ))


@pytest.mark.parametrize("action", ["repeat", "close"])
async def test_session_stays_open_until_lookup_finishes(action):
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_response(request):
        started.set()
        await release.wait()
        return httpx.Response(200, text=DETAIL.replace("39314", "12345"))

    scraper = Scraper()
    transport = httpx.MockTransport(slow_response)
    async with httpx.AsyncClient(transport=transport) as first, session(DETAIL) as second:
        scraper._client = first
        scraper._seen_classes.add("39314")
        scraper._bootstrap = AsyncMock(return_value=second)
        params = CourseParams(**dict(COURSE, class_number="12345"))
        slow = asyncio.create_task(scraper.lookup(params))
        await asyncio.wait_for(started.wait(), timeout=2)
        next_task = asyncio.create_task(
            scraper.lookup(CourseParams(**COURSE)) if action == "repeat" else scraper.close()
        )
        await asyncio.sleep(0)
        interrupted = first.is_closed or next_task.done()
        release.set()
        (details, _), result = await asyncio.wait_for(asyncio.gather(slow, next_task), timeout=2)
        assert not interrupted
        assert details.course_number == "12345"
        assert first.is_closed
        if action == "repeat":
            assert result[0].course_number == "39314"


async def test_cancelled_request_releases_lock_and_discards_session():
    started = asyncio.Event()

    async def stalled(request):
        started.set()
        await asyncio.Event().wait()

    scraper = Scraper()
    first = httpx.AsyncClient(transport=httpx.MockTransport(stalled))
    scraper._client = first
    params = CourseParams(**COURSE)
    task = asyncio.create_task(scraper.lookup(params))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert first.is_closed
    async with session(DETAIL) as second:
        scraper._bootstrap = AsyncMock(return_value=second)
        details, _ = await asyncio.wait_for(scraper.lookup(params), timeout=2)
        assert details.course_number == "39314"


async def test_request_timings_separate_queue_bootstrap_and_retries(tmp_path, monkeypatch):
    report = tmp_path / "poll.json"
    monkeypatch.setenv("POLL_REPORT_PATH", str(report))
    now = 10
    monkeypatch.setattr("cuny_tracker.scraper.monotonic", lambda: now)
    monkeypatch.setattr("cuny_tracker.timings.monotonic", lambda: now)
    responses = iter([(200, 0.125), (429, 0.5), (200, 0.25), (200, 1)])

    def respond(request):
        nonlocal now
        status, duration = next(responses)
        now += duration
        return httpx.Response(status, text=DETAIL)

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(
        transport=httpx.MockTransport(respond), **kw
    ))
    scraper = Scraper()
    with record_timings():
        async with scraper._lock:
            task = asyncio.create_task(scraper.lookup(CourseParams(**COURSE), poll_position=7))
            await asyncio.sleep(0)
            now += 2
        await task
        await scraper.close()

    path = tmp_path / "cuny-timings.jsonl"
    rows = list(map(json.loads, path.read_text().splitlines()))
    assert [(r["method"], r["attempt"], r["status"], r["elapsed_ms"]) for r in rows] == [
        ("POST", 1, 200, 125), ("GET", 1, 429, 500),
        ("POST", 2, 200, 250), ("GET", 2, 200, 1000),
    ]
    assert [r["wait_ms"] for r in rows] == [2000, None, None, None]
    assert all(r["poll_position"] == 7 for r in rows)
    assert all(datetime.fromisoformat(r["started"]).tzinfo == timezone.utc for r in rows)
    assert not report.exists()


async def test_timing_log_keeps_timeouts_private_across_restarts(tmp_path, monkeypatch):
    monkeypatch.setenv("POLL_REPORT_PATH", str(tmp_path / "poll.json"))

    def timeout(request):
        raise httpx.ReadTimeout(f"private data {request.url}")

    for _ in range(2):
        scraper = Scraper()
        scraper._retry_after = float("inf")
        with record_timings():
            async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
                scraper._client = client
                with pytest.raises(ScrapeError):
                    await scraper.lookup(CourseParams(**COURSE))

    raw = (tmp_path / "cuny-timings.jsonl").read_text()
    assert "private data" not in raw and "class_number" not in raw and "https://" not in raw
    rows = list(map(json.loads, raw.splitlines()))
    assert len(rows) == 2
    assert all(r["status"] is None and r["error"] == "ReadTimeout" for r in rows)
    assert all(r["poll_position"] is None for r in rows)


@pytest.mark.parametrize("html, status", [
    ("<form>Search</form>", 200),
    (DETAIL.replace("39314", "12345"), 200),
    ("", 503),
], ids=["expired session", "wrong class", "service unavailable"])
async def test_bad_response_retries_with_fresh_session(html, status):
    scraper = Scraper()
    async with session(html, status) as bad, session(DETAIL) as good:
        scraper._bootstrap = AsyncMock(side_effect=[bad, good])
        details, _ = await scraper.lookup(CourseParams(**COURSE))
        assert details.course_number == "39314"
        assert scraper._bootstrap.await_count == 2


async def test_startup_grace_expires_until_first_poll_completes(monkeypatch):
    health = scheduler.PollHealth(15)
    monkeypatch.setattr(main.app.state, "health", health, raising=False)
    elapsed = 0
    monkeypatch.setattr(scheduler, "monotonic", lambda: health.started_at + elapsed)
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        for elapsed in (0, 599.99):
            response = await api.get("/health")
            assert response.status_code == 200
            assert response.json() == {"status": "starting"}
        elapsed = 600
        response = await api.get("/health")
        assert response.status_code == 503
        assert response.json() == {"status": "startup_timeout"}
        health.record("ok")
        response = await api.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("database_url, error, status, expected", [
    ("test", None, 200, "starting"),
    (None, None, 503, "unconfigured"),
    ("test", RuntimeError("unavailable"), 503, "failed"),
])
async def test_database_health_at_startup(monkeypatch, database_url, error, status, expected):
    settings = replace(main.get_settings(), database_url=database_url)
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(db, "init_db", AsyncMock(side_effect=error))
    monkeypatch.delenv("POLL_REPORT_PATH", raising=False)
    app = main.app
    monkeypatch.setattr(app, "state", SimpleNamespace())
    transport = httpx.ASGITransport(app=app)
    async with main.lifespan(app), httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        response = await api.get("/health")
        assert response.status_code == status
        assert response.json() == {"status": expected}


async def test_failed_poll_does_not_refresh_cache_or_report_healthy(monkeypatch):
    monkeypatch.delenv("POLL_REPORT_PATH", raising=False)
    health = scheduler.PollHealth(15)
    scraper = Scraper()
    monkeypatch.setattr(main.app.state, "health", health, raising=False)
    monkeypatch.setattr(main.app.state, "scraper", scraper, raising=False)
    monkeypatch.setattr(db, "get_conn", nullcontext)
    monkeypatch.setattr(db, "fetch_pollable_courses", AsyncMock(return_value=[dict(COURSE, id=1)]))
    monkeypatch.setattr(db, "update_course_cache", AsyncMock())
    monkeypatch.setattr(db, "fetch_subscriptions_for_course", AsyncMock(return_value=[]))
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        assert (await api.get("/health")).status_code == 200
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


async def test_only_successful_opening_email_advances_subscription(monkeypatch):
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


async def test_lookup_rejects_wrong_session():
    scraper = Scraper()
    async with session(DETAIL) as client:
        scraper._bootstrap = AsyncMock(return_value=client)
        with pytest.raises(ScrapeError, match="Session mismatch"):
            await scraper.lookup(CourseParams(**dict(COURSE, session="Winter")))


async def test_graduate_center_alias():
    html = DETAIL.replace("Main - Baruch College", "Main - The Graduate Center")
    scraper = Scraper()
    async with session(html) as first, session(html) as second:
        scraper._bootstrap = AsyncMock(side_effect=[first, second])
        details, _ = await scraper.lookup(CourseParams(**dict(COURSE, institution="Graduate Center")))
        assert details.course_number == "39314"
        with pytest.raises(ScrapeError, match="Institution mismatch"):
            await scraper.lookup(CourseParams(**COURSE))


@pytest.mark.parametrize("institution", ["Baruch College", "Queens College"])
async def test_repeated_class_number_refreshes_session_even_after_mismatch(institution):
    scraper = Scraper()
    async with session(DETAIL) as first, session("<form>Search</form>") as second:
        scraper._bootstrap = AsyncMock(side_effect=[first, second])
        params = CourseParams(**dict(COURSE, institution=institution))
        if institution == COURSE["institution"]:
            await scraper.lookup(params)
        else:
            with pytest.raises(ScrapeError, match="Institution mismatch"):
                await scraper.lookup(params)
        with pytest.raises(ScrapeError, match="Could not verify"):
            await scraper.lookup(CourseParams(**dict(COURSE, term="Spring Term", year=2027)))
        assert scraper._bootstrap.await_count == 2
