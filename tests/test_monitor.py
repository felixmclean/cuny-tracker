import os
from contextlib import nullcontext
from io import BytesIO
from unittest.mock import AsyncMock, Mock, call

import pytest

from cuny_tracker import scheduler
from cuny_tracker.scraper import ScrapeError
from tools import monitor


def test_outage_and_recovery_are_sent_once(tmp_path, monkeypatch):
    url = "https://example.org/health"
    state = tmp_path / "status"
    states = [False, True, False, False, False, True, True]
    monkeypatch.setattr(monitor, "healthy", Mock(side_effect=states))
    send = Mock()
    monkeypatch.setattr(monitor, "send_alert", send)
    for _ in states:
        monitor.check(url, state)
    assert send.call_args_list == [call(url, recovered=False), call(url, recovered=True)]


def test_starting_does_not_trigger_outage_or_recovery(tmp_path, monkeypatch):
    state = tmp_path / "status"
    send = Mock()
    monkeypatch.setattr(monitor, "send_alert", send)
    monkeypatch.setattr(monitor, "urlopen", lambda *a, **kw: BytesIO(b'{"status":"starting"}'))
    for previous in ("ok", "down"):
        state.write_text(previous)
        monitor.check("test", state)
        monitor.check("test", state)
        assert state.read_text() == previous
    send.assert_not_called()


def test_monitor_retries_mail_failure(tmp_path, monkeypatch):
    state = tmp_path / "status"
    monkeypatch.setattr(monitor, "healthy", lambda url: False)
    send = Mock(side_effect=[OSError, None])
    monkeypatch.setattr(monitor, "send_alert", send)
    monitor.check("test", state)
    with pytest.raises(OSError):
        monitor.check("test", state)
    assert state.read_text() == "pending"
    monitor.check("test", state)
    assert state.read_text() == "down"


@pytest.mark.anyio
async def test_grouped_class_warnings_and_recovery(tmp_path, monkeypatch):
    report, state = tmp_path / "report", tmp_path / "classes"
    monkeypatch.setenv("POLL_REPORT_PATH", str(report))
    health = scheduler.PollHealth(15)
    courses = [
        dict(id=i, institution="City College", class_number=str(10000 + i), year=2027,
             term="Spring Term", session="Regular Academic Session", subscription_count=i)
        for i in range(1, 6)
    ]
    failing = {1, 2}

    async def process(conn, scraper, url, course, position):
        if course["id"] in failing:
            raise ScrapeError("Institution mismatch")
        return True

    monkeypatch.setattr(scheduler.db, "get_conn", nullcontext)
    monkeypatch.setattr(scheduler.db, "fetch_pollable_courses", AsyncMock(return_value=courses))
    monkeypatch.setattr(scheduler, "_process_course", process)
    send = Mock()
    monkeypatch.setattr(monitor, "send_message", send)

    async def poll():
        await scheduler.poll_once(None, "", health)
        for _ in range(3):
            monitor.check_classes(report, state)

    for _ in range(3):
        await poll()
    send.assert_not_called()
    assert health.status() == "degraded"
    await poll()
    await poll()
    send.assert_called_once()
    subject, body = send.call_args.args
    assert "2 classes" in subject
    assert "#10001" in body and "#10002" in body and "Institution mismatch" in body
    assert "Affected subscriptions: 3" in body and "Successful checks: 3/5" in body
    courses.pop(1)
    failing.clear()
    await poll()
    assert send.call_count == 2
    subject, body = send.call_args.args
    assert "recovered" in subject and "#10001" in body and "#10002" not in body
    failing.add(1)
    for _ in range(4):
        await poll()
    assert send.call_count == 3


def test_class_alert_retry_and_streak_reset(tmp_path, monkeypatch):
    report, state = tmp_path / "report", tmp_path / "classes"
    course = dict(id=1, institution="City College", class_number="10001", year=2027,
                  term="Spring Term", session="Winter", subscription_count=1)
    send = Mock(side_effect=[OSError, None, OSError, None])
    monkeypatch.setattr(monitor, "send_message", send)
    for failed in [True, True, True, False, True, True, True]:
        errors = {1: "Could not verify class details"} if failed else {}
        scheduler.write_poll_report(report, [course], errors, 15)
        monitor.check_classes(report, state)
    send.assert_not_called()
    scheduler.write_poll_report(report, [course], errors, 15)
    os.utime(report, (0, 0))
    monitor.check_classes(report, state)
    send.assert_not_called()
    os.utime(report, None)
    for errors in [{1: "Could not verify class details"}, {}]:
        scheduler.write_poll_report(report, [course], errors, 15)
        with pytest.raises(OSError):
            monitor.check_classes(report, state)
        monitor.check_classes(report, state)
        monitor.check_classes(report, state)
    assert send.call_count == 4
