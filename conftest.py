"""
The schedule lives in the on-call Worker, so tests replace the HTTP fetch
with a fixed in-memory rotation. It is the rotation the Worker was seeded
with (Ralph, Hussein, Ahmad from 2026-09-28; see worker/src/rotation.ts SEED),
so existing expectations like "Ahmad's week of 2026-10-12, Ralph next" hold.
"""
from datetime import date, timedelta

import pytest

import oncall_config

# The Worker has its own (vitest) suite; don't let pytest wander into node_modules.
collect_ignore = ["worker"]

FAKE_TEAM = [
    {"name": "Ralph Rizk", "slack_user_id": "U0A9K9QTY2X"},
    {"name": "Hussein Yassine", "slack_user_id": "U09G7RFKQDN"},
    {"name": "Ahmad Abdel Sater", "slack_user_id": "U0ACRNBP04R"},
]
FAKE_ROTATION_START = date(2026, 9, 28)


def fake_fetch_schedule(week_start, weeks):
    assert week_start.weekday() == 0, f"asked for a week starting on a non-Monday: {week_start}"
    people = []
    for i in range(weeks):
        elapsed = (week_start + timedelta(weeks=i) - FAKE_ROTATION_START).days // 7
        people.append(dict(FAKE_TEAM[elapsed % len(FAKE_TEAM)]))
    return people


@pytest.fixture(autouse=True)
def fake_worker_schedule(request, monkeypatch):
    # test_oncall_config.py exercises the real fetch against a mocked HTTP layer.
    if request.module.__name__ != "test_oncall_config":
        monkeypatch.setattr(oncall_config, "_fetch_schedule", fake_fetch_schedule)
