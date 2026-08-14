from datetime import date
from datetime import datetime as real_datetime

import pytest

import slack_utils as su


def test_week_marker_formats_iso_week():
    monday = date(2026, 8, 10)
    assert su.week_marker(monday) == f"Week {monday.isocalendar().week}"


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_is_target_local_hour_true(monkeypatch):
    class FakeDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(2026, 8, 14, 8, 30, tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)
    assert su.is_target_local_hour("UTC", 8) is True


def test_is_target_local_hour_false_outside_window(monkeypatch):
    class FakeDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(2026, 8, 14, 9, 30, tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)
    assert su.is_target_local_hour("UTC", 8) is False


def test_already_announced_true_when_marker_present(monkeypatch):
    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": True, "messages": [{"text": "unrelated"}, {"text": "Week 33 update"}]})

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.already_announced("token", "C123", "Week 33") is True


def test_already_announced_false_when_marker_absent(monkeypatch):
    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": True, "messages": [{"text": "unrelated"}]})

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.already_announced("token", "C123", "Week 33") is False


def test_already_announced_fails_open_on_api_error(monkeypatch):
    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": False, "error": "not_in_channel"})

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.already_announced("token", "C123", "Week 33") is False


def test_open_dm_returns_channel_id(monkeypatch):
    def fake_post(url, headers, json, timeout):
        return FakeResponse({"ok": True, "channel": {"id": "D123"}})

    monkeypatch.setattr(su.requests, "post", fake_post)
    assert su.open_dm("token", "U123") == "D123"


def test_open_dm_raises_on_api_error(monkeypatch):
    def fake_post(url, headers, json, timeout):
        return FakeResponse({"ok": False, "error": "user_not_found"})

    monkeypatch.setattr(su.requests, "post", fake_post)
    with pytest.raises(Exception):
        su.open_dm("token", "U123")


def test_post_message_succeeds_silently(monkeypatch):
    def fake_post(url, headers, json, timeout):
        return FakeResponse({"ok": True})

    monkeypatch.setattr(su.requests, "post", fake_post)
    su.post_message("token", "C123", "hello")


def test_post_message_raises_on_api_error(monkeypatch):
    def fake_post(url, headers, json, timeout):
        return FakeResponse({"ok": False, "error": "channel_not_found"})

    monkeypatch.setattr(su.requests, "post", fake_post)
    with pytest.raises(Exception):
        su.post_message("token", "C123", "hello")
