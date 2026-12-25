import asyncio
import os
from contextlib import asynccontextmanager
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from cuny_tracker import db


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs disposable Postgres")
def test_lifetime_counts(monkeypatch):
    async def run():
        async with await psycopg.AsyncConnection.connect(
            os.environ["TEST_DATABASE_URL"], row_factory=dict_row
        ) as conn, conn.transaction(force_rollback=True):
            schema = "test_" + uuid4().hex
            await conn.execute(f"CREATE SCHEMA {schema}")
            await conn.execute(f"SET LOCAL search_path TO {schema}")

            @asynccontextmanager
            async def get_conn():
                yield conn

            async def stats():
                row = await (await conn.execute("SELECT * FROM tracker_stats")).fetchone()
                return tuple(row.values())

            async def course(term_code):
                row = await (await conn.execute(
                    "INSERT INTO courses (class_number, institution, term, year, session, term_code) "
                    "VALUES ('123', 'Baruch College', 'Spring Term', %s, 'Regular', %s) RETURNING id",
                    (2026 if term_code == "1262" else 2027, term_code),
                )).fetchone()
                return row["id"]

            monkeypatch.setattr(db, "get_conn", get_conn)
            await conn.execute(db.SCHEMA)
            first = await course("1262")
            await conn.execute(
                "INSERT INTO subscriptions (course_id,email,unsubscribe_token,notified_at) "
                "VALUES (%s, 'One@example.org', 'initial', now())", (first,),
            )
            await db.init_db()
            await db.init_db()
            assert await stats() == (1, 1, 1, 1)
            await db.delete_subscription_by_token(conn, "initial")
            assert await stats() == (1, 1, 1, 1)
            assert await db.fetch_pollable_courses(conn) == []

            again = await course("1262")
            assert await db.create_subscription(conn, again, "one@example.org", "a", "Closed")
            assert not await db.create_subscription(conn, again, "one@example.org", "b", "Closed")
            assert await db.create_subscription(conn, again, "two@example.org", "c", "Closed")
            assert await stats() == (2, 1, 3, 1)
            new = await course("1272")
            assert await db.create_subscription(conn, new, "two@example.org", "d", "Closed")
            courses = await db.fetch_pollable_courses(conn)
            assert [(c["id"], c["subscription_count"]) for c in courses] == [(again, 2), (new, 1)]
            sub, = await db.fetch_subscriptions_for_course(conn, new)
            await db.update_subscription(conn, sub["id"], "Open", notified=True)
            await db.update_subscription(conn, sub["id"], "Closed")
            await db.update_subscription(conn, sub["id"], "Open", notified=True)
            await db.delete_subscription_by_token(conn, "d")
            await db.init_db()
            assert await stats() == (2, 2, 4, 3)

    asyncio.run(run())
