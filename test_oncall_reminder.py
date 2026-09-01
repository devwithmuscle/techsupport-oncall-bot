from datetime import date, timedelta
from datetime import datetime as real_datetime

import pytest

import oncall_reminder
import slack_utils as su
from oncall_reminder import build_message, get_next_monday
from slack_utils import week_marker


@pytest.mark.parametrize(
    "today, expected",
    [
        (date(2026, 8, 10), date(2026, 8, 17)),  # Monday -> the following Monday
        (date(2026, 8, 11), date(2026, 8, 17)),  # Tuesday -> upcoming Monday
        (date(2026, 8, 16), date(2026, 8, 17)),  # Sunday -> next-day Monday
    ],
)
def test_get_next_monday(today, expected):
    result = get_next_monday(today)
    assert result == expected
    assert result.weekday() == 0


def test_build_message_includes_week_marker_with_year():
    monday = date(2026, 8, 17)
    sunday = monday + timedelta(days=6)
    text = build_message(monday, sunday)
    assert "Week 34-2026" in text


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _run_main_at(monkeypatch, when, history_messages=None):
    """Runs oncall_reminder.main() as if it were a real scheduled run at
    `when` (a datetime), with Slack history returning `history_messages`
    (default: none, i.e. nothing announced yet). Returns the list of
    chat.postMessage payloads that were sent."""
    class FakeDateTime:
        @staticmethod
        def now(tz):
            return when.replace(tzinfo=tz)

    # Patch datetime at its source in slack_utils, not the `local_now` name
    # oncall_reminder imported - is_due() calls local_now() internally from
    # slack_utils's own globals, so patching the copy in oncall_reminder's
    # namespace wouldn't affect it.
    monkeypatch.setattr(su, "datetime", FakeDateTime)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    # Unset: an ordinary run (scheduled, or an external cron dispatch), which
    # must respect the due/duplicate checks rather than sending unconditionally.
    monkeypatch.delenv("FORCE_POST", raising=False)

    posted = []

    def fake_get(url, headers, params, timeout):
        return FakeResponse({"ok": True, "messages": history_messages or [], "response_metadata": {"next_cursor": ""}})

    def fake_post(url, headers, json, timeout):
        if url.endswith("conversations.open"):
            return FakeResponse({"ok": True, "channel": {"id": "D1"}})
        if url.endswith("chat.postMessage"):
            posted.append(json)
            return FakeResponse({"ok": True})
        raise AssertionError(f"unexpected POST to {url}")

    monkeypatch.setattr(su.requests, "get", fake_get)
    monkeypatch.setattr(su.requests, "post", fake_post)

    oncall_reminder.main()
    return posted


# This week's own reminder (marker for Aug 17, the Monday of the week
# containing every "on-time"/"not yet due"/"late catch-up" scenario below)
# is assumed already sent, same as a normal healthy week - these tests are
# about the *next* week's reminder, not a same-week catch-up.
_THIS_WEEK_ALREADY_ANNOUNCED = [{"text": f"posted for {week_marker(date(2026, 8, 17))}"}]


def test_reminder_sends_on_time_friday_morning(monkeypatch):
    posted = _run_main_at(
        monkeypatch, real_datetime(2026, 8, 21, 8, 0), history_messages=_THIS_WEEK_ALREADY_ANNOUNCED
    )  # Friday
    assert len(posted) == 1
    assert week_marker(date(2026, 8, 24)) in posted[0]["text"]  # the following Monday


def test_reminder_not_yet_due_before_friday(monkeypatch):
    posted = _run_main_at(
        monkeypatch, real_datetime(2026, 8, 19, 12, 0), history_messages=_THIS_WEEK_ALREADY_ANNOUNCED
    )  # Wednesday
    assert posted == []


def test_reminder_catches_up_late_saturday_if_friday_was_missed(monkeypatch):
    posted = _run_main_at(
        monkeypatch, real_datetime(2026, 8, 22, 9, 0), history_messages=_THIS_WEEK_ALREADY_ANNOUNCED
    )  # Saturday
    assert len(posted) == 1
    assert week_marker(date(2026, 8, 24)) in posted[0]["text"]


def test_reminder_catches_up_on_monday_if_whole_weekend_was_missed(monkeypatch):
    """Regression test for the bug found in review: if the reminder never
    fired Friday through Sunday, the reminder for the week that just started
    (whose on-call handoff is happening that very day) must still go out -
    not get silently skipped in favor of the week after."""
    posted = _run_main_at(monkeypatch, real_datetime(2026, 8, 24, 10, 0))  # Monday itself
    assert len(posted) == 1
    assert week_marker(date(2026, 8, 24)) in posted[0]["text"]  # this week, not next


def test_reminder_skips_duplicate_when_already_announced(monkeypatch):
    marker = week_marker(date(2026, 8, 24))
    posted = _run_main_at(
        monkeypatch,
        real_datetime(2026, 8, 24, 10, 0),
        history_messages=[{"text": f"some message with {marker} in it"}],
    )
    assert posted == []
