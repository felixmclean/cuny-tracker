import os
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from cuny_tracker import db, main, scheduler
from cuny_tracker.models import CourseAvailabilities, CourseDetails


@pytest.fixture
async def conn(monkeypatch):
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("needs disposable Postgres")
    async with await psycopg.AsyncConnection.connect(
        os.environ["TEST_DATABASE_URL"], row_factory=dict_row
    ) as conn, conn.transaction(force_rollback=True):
        schema = "test_" + uuid4().hex
        await conn.execute(f"CREATE SCHEMA {schema}")
        await conn.execute(f"SET LOCAL search_path TO {schema}")

        monkeypatch.setattr(db, "get_conn", lambda: nullcontext(conn))
        await conn.execute(db.SCHEMA)
        yield conn


async def stats(conn):
    row = await (await conn.execute("SELECT * FROM tracker_stats")).fetchone()
    return tuple(row.values())


@pytest.mark.anyio
async def test_lifetime_counts(conn, monkeypatch):
    course = await conn.execute("""
        INSERT INTO courses (class_number, institution, term, year, session, term_code,
                             status, waitlist_capacity, currently_waitlisted)
        VALUES ('123', 'Baruch College', 'Spring Term', 2026, 'Regular Academic Session',
                '1262', 'Closed', '5', '5') RETURNING id
    """)
    first = (await course.fetchone())["id"]
    await conn.execute(
        "INSERT INTO subscriptions (course_id,email,unsubscribe_token,notified_at) "
        "VALUES (%s, 'One@example.org', 'initial', now())", (first,),
    )
    await db.init_db()
    await db.init_db()
    initial, = await db.fetch_subscriptions_for_course(conn, first)
    assert initial["waitlist_full"] is True
    assert await stats(conn) == (1, 1, 1, 1)
    await db.delete_subscription_by_token(conn, "initial")
    assert await stats(conn) == (1, 1, 1, 1)
    assert await db.fetch_pollable_courses(conn) == []

    settings = SimpleNamespace(db_configured=True, base_url="https://example.org")
    details = CourseDetails("123", "MTH 3020", "Calculus III", "", "", "", "")
    avail = CourseAvailabilities("Closed", "30", "5", "30", "5", "0")
    scraper = SimpleNamespace(lookup=AsyncMock(return_value=(details, avail)))
    confirm = AsyncMock(side_effect=[False, True, True, True])
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main.app.state, "scraper", scraper, raising=False)
    monkeypatch.setattr(main, "send_confirmation", confirm)
    payload = dict(class_number="123", institution="Baruch College", session="Regular Academic Session",
                   term="Spring Term", year=2027, email="two@example.org")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                 base_url=settings.base_url) as api:
        for status, capacity, used, message in [
            ("Open", "0", "0", "This class is already open."),
            ("Open", "5", "5", "This class is already open."),
            ("Wait List", "5", "4", "A waitlist spot is already available."),
        ]:
            avail.status, avail.waitlist_capacity, avail.currently_waitlisted = status, capacity, used
            available = await api.post("/subscribe", json=payload)
            assert available.json()["info"] == message
            assert not available.json()["ok"]
        confirm.assert_not_awaited()
        assert await stats(conn) == (1, 1, 1, 1)
        assert await (await conn.execute("SELECT id FROM courses")).fetchone() is None

        lookup = {key: value for key, value in payload.items() if key != "email"}
        avail.status, avail.waitlist_capacity, avail.currently_waitlisted = "Wait List", "5", "4"
        assert (await api.get("/status", params=lookup)).json()["status"] == "Waitlist"
        avail.currently_waitlisted = "5"
        assert (await api.get("/status", params=lookup)).json()["status"] == "Closed"
        failed = await api.post("/subscribe", json=payload)
        assert failed.status_code == 503 and not failed.json()["ok"]
        assert await stats(conn) == (1, 1, 1, 1)
        assert await (await conn.execute("SELECT id FROM courses")).fetchone() is None

        retry = await api.post("/subscribe", json=payload)
        assert retry.json()["emailed"]
        assert confirm.await_args.args[0]["has_waitlist"]
        unsubscribe_url = confirm.await_args.args[2]
        duplicate = await api.post("/subscribe", json=payload)
        assert duplicate.json()["already"]
        assert payload["class_number"] in duplicate.json()["message"]
        assert confirm.await_count == 2
        assert await stats(conn) == (2, 2, 2, 1)

        avail.status = "Closed"
        avail.waitlist_capacity = avail.currently_waitlisted = "0"
        for email in ("one@example.org", "two@example.org"):
            response = await api.post("/subscribe", json=dict(payload, email=email, year=2026))
            assert response.json()["emailed"]
            assert not confirm.await_args.args[0]["has_waitlist"]

    courses = await db.fetch_pollable_courses(conn)
    assert [(c["year"], c["subscription_count"]) for c in courses] == [(2027, 1), (2026, 2)]
    waitlist = AsyncMock(side_effect=[False, True, True])
    seat = AsyncMock(return_value=True)
    monkeypatch.setattr(scheduler, "send_waitlist_notification", waitlist)
    monkeypatch.setattr(scheduler, "send_open_notification", seat)

    async def poll(status, used):
        avail.status, avail.currently_waitlisted = status, used
        return await scheduler._process_course(conn, scraper, settings.base_url, courses[0])

    avail.waitlist_capacity = "5"
    assert await poll("Open", "0")
    seat.assert_not_awaited()
    assert not await poll("Wait List", "4")
    await db.init_db()
    assert await poll("Wait List", "4")
    assert await poll("Wait List", "3")
    assert waitlist.await_count == 2
    assert waitlist.await_args.args[2] == unsubscribe_url
    seat.assert_not_awaited()
    assert await stats(conn) == (2, 2, 4, 1)
    assert await poll("Open", "0")
    assert await poll("Closed", "5")
    assert await poll("Wait List", "4")
    assert waitlist.await_count == 3
    assert await poll("Open", "0")
    assert await poll("Closed", "3")
    assert await poll("Open", "0")
    seat.assert_not_awaited()
    assert await stats(conn) == (2, 2, 4, 1)
    avail.waitlist_capacity = "0"
    assert await scheduler._process_course(conn, scraper, settings.base_url, courses[1])
    assert seat.await_count == 2
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app)) as api:
        page = await api.get(unsubscribe_url)
        assert page.status_code == 200 and "MTH 3020 - 123." in page.text
        assert payload["email"] not in page.text
        reused = await api.get(unsubscribe_url)
        assert reused.status_code == 404 and "MTH 3020" not in reused.text
        one_click = await api.post(confirm.await_args.args[2])
        assert one_click.json() == {"ok": True}
    await db.init_db()
    assert await stats(conn) == (2, 2, 4, 3)
