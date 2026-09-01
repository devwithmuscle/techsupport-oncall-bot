from datetime import date, timedelta

import pytest

import oncall_config as cfg


def test_get_week_start_on_rotation_start():
    assert cfg.get_week_start(cfg.ROTATION_START) == cfg.ROTATION_START


def test_get_week_start_mid_week():
    mid_week_day = cfg.ROTATION_START + timedelta(days=3)
    assert cfg.get_week_start(mid_week_day) == cfg.ROTATION_START


def test_get_week_start_following_week():
    day = cfg.ROTATION_START + timedelta(days=9)
    assert cfg.get_week_start(day) == cfg.ROTATION_START + timedelta(days=7)


def test_get_week_start_before_rotation_start():
    day = cfg.ROTATION_START - timedelta(days=1)
    assert cfg.get_week_start(day) == cfg.ROTATION_START - timedelta(days=7)


def test_get_week_range_spans_monday_to_sunday():
    monday, sunday = cfg.get_week_range(cfg.ROTATION_START + timedelta(days=2))
    assert monday == cfg.ROTATION_START
    assert sunday == monday + timedelta(days=6)
    assert monday.weekday() == 0
    assert sunday.weekday() == 6


def test_find_person_by_id_known():
    person = cfg.TEAM[0]
    assert cfg.find_person_by_id(person["slack_user_id"]) == person


def test_find_person_by_id_unknown_raises():
    with pytest.raises(ValueError):
        cfg.find_person_by_id("U_NOT_A_REAL_ID")


def test_get_person_for_week_rotates_through_team():
    for n in range(len(cfg.TEAM) * 2):
        week_start = cfg.ROTATION_START + timedelta(weeks=n)
        assert cfg.get_person_for_week(week_start) == cfg.TEAM[n % len(cfg.TEAM)]


def test_get_person_for_week_override_takes_precedence(monkeypatch):
    override_week = cfg.ROTATION_START + timedelta(weeks=1)
    overridden_person = cfg.TEAM[-1]
    monkeypatch.setattr(
        cfg,
        "OVERRIDES",
        [{"week_start": override_week, "slack_user_id": overridden_person["slack_user_id"]}],
    )
    assert cfg.get_person_for_week(override_week) == overridden_person


def test_get_person_for_week_override_unknown_id_raises(monkeypatch):
    override_week = cfg.ROTATION_START + timedelta(weeks=1)
    monkeypatch.setattr(
        cfg,
        "OVERRIDES",
        [{"week_start": override_week, "slack_user_id": "U_NOT_A_REAL_ID"}],
    )
    with pytest.raises(ValueError):
        cfg.get_person_for_week(override_week)


def test_get_current_and_next_matches_consecutive_weeks():
    day = cfg.ROTATION_START + timedelta(weeks=2, days=3)
    current, nxt = cfg.get_current_and_next(day)
    week_start = cfg.get_week_start(day)
    assert current == cfg.get_person_for_week(week_start)
    assert nxt == cfg.get_person_for_week(week_start + timedelta(days=7))


def test_team_order_is_hussein_ralph_ahmad():
    """The rotation order is deliberate (Hussein #1, Ralph #2, Ahmad #3);
    position in TEAM is what drives it, so a reorder is a behaviour change."""
    assert [p["name"] for p in cfg.TEAM] == [
        "Hussein Yassine",
        "Ralph Rizk",
        "Ahmad Abdel Sater",
    ]


def test_reordering_the_team_did_not_shift_the_live_schedule():
    """Locks in the anchor realignment: TEAM was reordered and ROTATION_START
    moved a week earlier to cancel it out, so these real upcoming weeks must
    keep the assignments people had already planned around. If someone
    reorders TEAM again without redoing the anchor, this fails."""
    expected = {
        date(2026, 8, 31): "Ahmad Abdel Sater",
        date(2026, 9, 7): "Hussein Yassine",
        date(2026, 9, 14): "Ralph Rizk",
        date(2026, 9, 21): "Ahmad Abdel Sater",
        date(2026, 9, 28): "Hussein Yassine",
        date(2026, 10, 5): "Ralph Rizk",
    }
    for week_start, name in expected.items():
        assert cfg.get_person_for_week(week_start)["name"] == name, week_start
