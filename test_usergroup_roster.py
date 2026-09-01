from datetime import timedelta

import pytest

import oncall_config as cfg
import slack_utils as su


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _fake_slack(monkeypatch, groups, members, profiles):
    def fake_get(url, headers, params, timeout):
        if url.endswith("usergroups.list"):
            return FakeResponse({"ok": True, "usergroups": groups})
        if url.endswith("usergroups.users.list"):
            return FakeResponse({"ok": True, "users": members})
        if url.endswith("users.info"):
            return FakeResponse({"ok": True, "user": profiles[params["user"]]})
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr(su.requests, "get", fake_get)


def test_usergroup_roster_is_sorted_by_user_id(monkeypatch):
    """Order has to be deterministic: a Slack user group is an unordered set,
    so sorting by ID keeps the rotation reproducible between runs and immune
    to someone changing their display name."""
    _fake_slack(
        monkeypatch,
        groups=[{"id": "S1", "handle": "tech-support-oncall"}],
        members=["U0ACRNBP04R", "U09G7RFKQDN", "U0A9K9QTY2X"],  # deliberately unsorted
        profiles={
            "U09G7RFKQDN": {"profile": {"real_name": "Hussein Yassine"}},
            "U0A9K9QTY2X": {"profile": {"real_name": "Ralph Rizk"}},
            "U0ACRNBP04R": {"profile": {"real_name": "Ahmad Abdel Sater"}},
        },
    )
    roster = su.get_usergroup_members("token", "@tech-support-oncall")
    assert [p["slack_user_id"] for p in roster] == [
        "U09G7RFKQDN",
        "U0A9K9QTY2X",
        "U0ACRNBP04R",
    ]
    assert roster[0]["name"] == "Hussein Yassine"


def test_usergroup_handle_accepts_leading_at(monkeypatch):
    _fake_slack(
        monkeypatch,
        groups=[{"id": "S1", "handle": "oncall"}],
        members=["U1"],
        profiles={"U1": {"profile": {"real_name": "Someone"}}},
    )
    assert su.get_usergroup_members("token", "@oncall")[0]["name"] == "Someone"


def test_usergroup_missing_handle_lists_what_is_available(monkeypatch):
    _fake_slack(
        monkeypatch,
        groups=[{"id": "S1", "handle": "some-other-group"}],
        members=[],
        profiles={},
    )
    with pytest.raises(Exception, match="some-other-group"):
        su.get_usergroup_members("token", "tech-support-oncall")


def test_usergroup_empty_refuses_rather_than_rotating_nobody(monkeypatch):
    """An empty group must fail loudly - posting "nobody is on call", or
    crashing on a modulo-by-zero, are both worse than a retryable error."""
    _fake_slack(
        monkeypatch,
        groups=[{"id": "S1", "handle": "tech-support-oncall"}],
        members=[],
        profiles={},
    )
    with pytest.raises(Exception, match="no members"):
        su.get_usergroup_members("token", "tech-support-oncall")


def test_resolve_team_uses_static_list_when_usergroup_unset():
    assert cfg.ONCALL_USERGROUP is None, "default config should ship with the static list"
    assert cfg.resolve_team("token") == cfg.TEAM


def test_resolve_team_reads_usergroup_when_configured(monkeypatch):
    _fake_slack(
        monkeypatch,
        groups=[{"id": "S1", "handle": "oncall"}],
        members=["U2", "U1"],
        profiles={
            "U1": {"profile": {"real_name": "First"}},
            "U2": {"profile": {"real_name": "Second"}},
        },
    )
    monkeypatch.setattr(cfg, "ONCALL_USERGROUP", "oncall")
    assert [p["name"] for p in cfg.resolve_team("token")] == ["First", "Second"]


def test_rotation_rotates_through_the_passed_team():
    custom = [
        {"name": "A", "slack_user_id": "U1"},
        {"name": "B", "slack_user_id": "U2"},
    ]
    weeks = [
        cfg.get_person_for_week(cfg.ROTATION_START + timedelta(days=7 * i), custom)["name"]
        for i in range(4)
    ]
    assert weeks == ["A", "B", "A", "B"]
