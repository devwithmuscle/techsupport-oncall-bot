from datetime import date
from datetime import datetime as real_datetime
from zoneinfo import ZoneInfo

import pytest

import slack_utils as su

SINCE = real_datetime(2026, 8, 14, 8, 0, tzinfo=ZoneInfo("UTC"))


def test_week_marker_formats_iso_week_and_year():
    monday = date(2026, 8, 10)
    iso = monday.isocalendar()
    assert su.week_marker(monday) == f"Week {iso.week}-{iso.year}"


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_is_due_true_at_exact_target(monkeypatch):
    class FakeDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(2026, 8, 14, 8, 0, tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)
    assert su.is_due("UTC", real_datetime(2026, 8, 14, 8, 0)) is True


def test_is_due_true_when_run_fires_late(monkeypatch):
    """A run hours after the target moment still counts as due - the whole
    point of the catch-up gate is that lateness doesn't mean skip forever."""

    class FakeDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(2026, 8, 14, 12, 30, tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)
    assert su.is_due("UTC", real_datetime(2026, 8, 14, 8, 0)) is True


def test_is_due_true_when_target_day_was_entirely_missed(monkeypatch):
    """A run a full day+ after the target moment (e.g. every scheduled slot
    on the target day got dropped) still catches up."""

    class FakeDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(2026, 8, 15, 9, 0, tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)
    assert su.is_due("UTC", real_datetime(2026, 8, 14, 8, 0)) is True


def test_is_due_false_before_target(monkeypatch):
    class FakeDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(2026, 8, 14, 7, 59, tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)
    assert su.is_due("UTC", real_datetime(2026, 8, 14, 8, 0)) is False


def test_already_announced_true_when_marker_present(monkeypatch):
    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": True, "messages": [{"text": "unrelated"}, {"text": "Week 33 update"}]})

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.already_announced("token", "C123", "Week 33", since=SINCE) is True


def test_already_announced_false_when_marker_absent(monkeypatch):
    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": True, "messages": [{"text": "unrelated"}], "response_metadata": {"next_cursor": ""}})

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.already_announced("token", "C123", "Week 33", since=SINCE) is False


def test_already_announced_raises_rather_than_failing_open(monkeypatch):
    """Regression test for the 2026-09-01 incident: this used to return
    False ("proceed and post") on an API error. With the catch-up window
    open for up to a week across many scheduled runs, that meant posting on
    every single run for as long as the error persisted. Failing loudly
    instead surfaces the break (failed run -> GitHub emails admins) without
    spamming the channel, and the next scheduled run retries."""

    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": False, "error": "channel_not_found"})

    monkeypatch.setattr(su.requests, "get", fake_get)
    with pytest.raises(Exception, match="channel_not_found"):
        su.already_announced("token", "#tech-support", "Week 33", since=SINCE)


def test_already_announced_passes_since_as_oldest_param(monkeypatch):
    seen_params = []

    def fake_get(url, headers, params, timeout):
        seen_params.append(params)
        return FakeResponse({"ok": True, "messages": [], "response_metadata": {"next_cursor": ""}})

    monkeypatch.setattr(su.requests, "get", fake_get)
    su.already_announced("token", "C123", "Week 33", since=SINCE)
    assert seen_params[0]["oldest"] == SINCE.timestamp()


def test_already_announced_paginates_past_a_full_first_page(monkeypatch):
    """Regression test: a fixed-size page can't be trusted once the due
    window stays open for up to a week - a busy channel can easily push the
    marker past page one within that time, so already_announced() must keep
    paging through everything since `since`, not just the first page."""
    pages = [
        {"ok": True, "messages": [{"text": "unrelated 1"}], "response_metadata": {"next_cursor": "page2"}},
        {"ok": True, "messages": [{"text": "Week 33 update"}], "response_metadata": {"next_cursor": ""}},
    ]

    def fake_get(url, headers, params, timeout):
        return FakeResponse(pages.pop(0))

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.already_announced("token", "C123", "Week 33", since=SINCE) is True


def test_due_and_unannounced_true_when_due_and_unsent(monkeypatch):
    class FakeDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(2026, 8, 14, 12, 0, tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)

    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": True, "messages": [], "response_metadata": {"next_cursor": ""}})

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.due_and_unannounced("token", "UTC", real_datetime(2026, 8, 14, 8, 0), "C123", "Week 33") is True


def test_due_and_unannounced_false_when_not_due(monkeypatch):
    class FakeDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(2026, 8, 14, 7, 0, tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)

    def fake_get(url, headers, params, timeout):
        raise AssertionError("should not check history when not due")

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.due_and_unannounced("token", "UTC", real_datetime(2026, 8, 14, 8, 0), "C123", "Week 33") is False


def test_due_and_unannounced_false_when_already_sent(monkeypatch):
    class FakeDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(2026, 8, 14, 12, 0, tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)

    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": True, "messages": [{"text": "Week 33 already went out"}]})

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.due_and_unannounced("token", "UTC", real_datetime(2026, 8, 14, 8, 0), "C123", "Week 33") is False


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


def test_resolve_channel_id_finds_match(monkeypatch):
    def fake_get(url, headers, params, timeout):
        return FakeResponse({
            "ok": True,
            "channels": [{"name": "general", "id": "C1"}, {"name": "tech-support", "id": "C2"}],
            "response_metadata": {"next_cursor": ""},
        })

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.resolve_channel_id("token", "#tech-support") == "C2"


def test_resolve_channel_id_paginates(monkeypatch):
    pages = [
        {"ok": True, "channels": [{"name": "general", "id": "C1"}], "response_metadata": {"next_cursor": "page2"}},
        {"ok": True, "channels": [{"name": "tech-support", "id": "C2"}], "response_metadata": {"next_cursor": ""}},
    ]

    def fake_get(url, headers, params, timeout):
        return FakeResponse(pages.pop(0))

    monkeypatch.setattr(su.requests, "get", fake_get)
    assert su.resolve_channel_id("token", "tech-support") == "C2"


def test_resolve_channel_id_raises_when_not_found(monkeypatch):
    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": True, "channels": [], "response_metadata": {"next_cursor": ""}})

    monkeypatch.setattr(su.requests, "get", fake_get)
    with pytest.raises(Exception):
        su.resolve_channel_id("token", "#nonexistent")


def test_resolve_channel_id_raises_on_api_error(monkeypatch):
    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": False, "error": "missing_scope"})

    monkeypatch.setattr(su.requests, "get", fake_get)
    with pytest.raises(Exception):
        su.resolve_channel_id("token", "#tech-support")


def test_set_channel_topic_succeeds_silently(monkeypatch):
    def fake_post(url, headers, json, timeout):
        return FakeResponse({"ok": True})

    monkeypatch.setattr(su.requests, "post", fake_post)
    su.set_channel_topic("token", "C123", "On-call: Someone")


def test_set_channel_topic_raises_on_api_error(monkeypatch):
    def fake_post(url, headers, json, timeout):
        return FakeResponse({"ok": False, "error": "cant_update_topic"})

    monkeypatch.setattr(su.requests, "post", fake_post)
    with pytest.raises(Exception):
        su.set_channel_topic("token", "C123", "On-call: Someone")
