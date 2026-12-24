from unittest.mock import Mock, call

import pytest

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
