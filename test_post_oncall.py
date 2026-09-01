from datetime import date
from datetime import datetime as real_datetime

import post_oncall
import slack_utils as su
from post_oncall import build_message, build_topic


def test_build_message_mentions_current_and_next():
    monday = date(2026, 8, 10)  # Ahmad's week; Hussein is next
    text = build_message(monday)

    assert "<!channel>" not in text
    assert "Week 33-2026" in text
    assert "This week: <@U0ACRNBP04R>" in text
    assert "Next week: Hussein Yassine" in text


def test_build_topic_names_current_person():
    monday = date(2026, 8, 10)
    assert build_topic(monday) == "On-call: Ahmad Abdel Sater"


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _run_main_at(monkeypatch, when, history_messages=None, force=None):
    """Runs post_oncall.main() at simulated time `when`, with Slack channel
    history returning `history_messages` (default: none, i.e. nothing
    announced yet). `force` sets the FORCE_POST env var the workflow passes
    from its `force` input; leaving it None means an ordinary run (scheduled,
    or an external cron dispatch), which must respect the due/duplicate
    checks. Returns the chat.postMessage payloads that were sent."""

    class FakeDateTime:
        @staticmethod
        def now(tz):
            return when.replace(tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    if force is None:
        monkeypatch.delenv("FORCE_POST", raising=False)
    else:
        monkeypatch.setenv("FORCE_POST", force)

    posted = []

    def fake_get(url, headers, params, timeout):
        if url.endswith("conversations.history"):
            # Mirror the real API's contract: conversations.history takes a
            # channel ID, NOT a "#name". The previous version of this mock
            # accepted anything, which is why the suite stayed green while
            # production posted a duplicate on every run (2026-09-01).
            if not str(params["channel"]).startswith(("C", "D", "G")):
                return FakeResponse({"ok": False, "error": "channel_not_found"})
            return FakeResponse({"ok": True, "messages": history_messages or [], "response_metadata": {"next_cursor": ""}})
        if url.endswith("conversations.list"):
            return FakeResponse({
                "ok": True,
                "channels": [{"name": "tech-support", "id": "C1"}],
                "response_metadata": {"next_cursor": ""},
            })
        raise AssertionError(f"unexpected GET to {url}")

    def fake_post(url, headers, json, timeout):
        if url.endswith("chat.postMessage"):
            posted.append(json)
            return FakeResponse({"ok": True})
        if url.endswith("conversations.setTopic"):
            return FakeResponse({"ok": True})
        raise AssertionError(f"unexpected POST to {url}")

    monkeypatch.setattr(su.requests, "get", fake_get)
    monkeypatch.setattr(su.requests, "post", fake_post)

    post_oncall.main()
    return posted


def test_post_oncall_sends_on_time_monday_morning(monkeypatch):
    posted = _run_main_at(monkeypatch, real_datetime(2026, 8, 24, 7, 0))  # Monday, exactly on target
    assert len(posted) == 1
    assert "Week 35-2026" in posted[0]["text"]


def test_post_oncall_not_yet_due_before_target(monkeypatch):
    posted = _run_main_at(monkeypatch, real_datetime(2026, 8, 24, 6, 0))  # Monday, before 07:00
    assert posted == []


def test_post_oncall_catches_up_when_the_exact_hour_was_missed(monkeypatch):
    """Regression test for the original bug: if the 07:00 Monday attempt
    never fires (GitHub dropped it, as happened 2026-08-31), a later run
    the same day must still deliver the message - not skip forever because
    it missed the one exact hour."""
    posted = _run_main_at(monkeypatch, real_datetime(2026, 8, 24, 12, 30))  # same Monday, hours later
    assert len(posted) == 1
    assert "Week 35-2026" in posted[0]["text"]


def test_post_oncall_catches_up_the_next_day_if_the_whole_target_day_was_missed(monkeypatch):
    posted = _run_main_at(monkeypatch, real_datetime(2026, 8, 25, 9, 0))  # Tuesday - Monday entirely missed
    assert len(posted) == 1
    assert "Week 35-2026" in posted[0]["text"]


def test_post_oncall_skips_duplicate_when_already_posted(monkeypatch):
    posted = _run_main_at(
        monkeypatch,
        real_datetime(2026, 8, 24, 12, 30),
        history_messages=[{"text": "some earlier post with Week 35-2026 in it"}],
    )
    assert posted == []


def test_dispatch_without_force_still_dedups(monkeypatch):
    """The safety property that makes an external cron trigger viable: an
    ordinary workflow_dispatch (what cron-job.org fires, sending no inputs)
    must still respect the duplicate check. If it didn't, every external
    trigger would repost - the 2026-09-01 spam, re-created by design."""
    posted = _run_main_at(
        monkeypatch,
        real_datetime(2026, 8, 24, 12, 30),
        history_messages=[{"text": "already posted Week 35-2026"}],
        force="false",
    )
    assert posted == []


def test_dispatch_with_force_posts_regardless(monkeypatch):
    """force=true is the deliberate human-testing escape hatch: it posts even
    when this week's message already went out."""
    posted = _run_main_at(
        monkeypatch,
        real_datetime(2026, 8, 24, 12, 30),
        history_messages=[{"text": "already posted Week 35-2026"}],
        force="true",
    )
    assert len(posted) == 1


def test_post_oncall_checks_history_with_a_channel_id_not_a_name(monkeypatch):
    """Regression test for the 2026-09-01 duplicate-spam incident: main()
    must resolve "#tech-support" to a channel ID before the duplicate check,
    because conversations.history has no "#name" fallback. Passing the name
    made every check fail, and the bot reposted on every scheduled run."""
    seen_history_channels = []

    class FakeDateTime:
        @staticmethod
        def now(tz):
            return real_datetime(2026, 8, 24, 12, 30).replace(tzinfo=tz)

    monkeypatch.setattr(su, "datetime", FakeDateTime)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.delenv("FORCE_POST", raising=False)

    def fake_get(url, headers, params, timeout):
        if url.endswith("conversations.history"):
            seen_history_channels.append(params["channel"])
            return FakeResponse({"ok": True, "messages": [], "response_metadata": {"next_cursor": ""}})
        if url.endswith("conversations.list"):
            return FakeResponse({
                "ok": True,
                "channels": [{"name": "tech-support", "id": "C1"}],
                "response_metadata": {"next_cursor": ""},
            })
        raise AssertionError(f"unexpected GET to {url}")

    def fake_post(url, headers, json, timeout):
        return FakeResponse({"ok": True})

    monkeypatch.setattr(su.requests, "get", fake_get)
    monkeypatch.setattr(su.requests, "post", fake_post)

    post_oncall.main()

    assert seen_history_channels, "duplicate check never ran"
    for channel in seen_history_channels:
        assert not channel.startswith("#"), f"passed a channel name to conversations.history: {channel!r}"
        assert channel == "C1"
