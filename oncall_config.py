"""
Who is on call - fetched from the on-call Worker (worker/), which owns the
schedule. The rotation, swaps and cover are all changed from Slack with
/oncall, so nothing here needs editing (or a push) when the schedule changes.

Both post_oncall.py and oncall_reminder.py import from here.

Needs two environment variables (set in the workflows from repo settings):
  ONCALL_API_URL    the Worker's base URL, e.g. https://techsupport-oncall.<acct>.workers.dev
  ONCALL_API_TOKEN  the bearer token the Worker's /api/schedule expects

If the Worker can't be reached this RAISES, so the run fails visibly and the
next scheduled run retries - the same fail-loudly choice as the duplicate
check in slack_utils.already_announced(). Posting a stale or guessed name
would be worse than posting a few hours late.
"""
import os
from datetime import timedelta

import requests

LOCAL_TZ = "Asia/Beirut"


def get_week_start(day):
    """Monday of the week containing `day`."""
    return day - timedelta(days=day.weekday())


def get_week_range(day):
    """(Monday, Sunday) of the week containing `day`."""
    week_start = get_week_start(day)
    return week_start, week_start + timedelta(days=6)


def _fetch_schedule(week_start, weeks):
    """
    [{"name", "slack_user_id"}, ...] for `weeks` consecutive weeks starting
    at the Monday `week_start`, from the Worker's /api/schedule.
    """
    base = os.environ.get("ONCALL_API_URL", "").rstrip("/")
    token = os.environ.get("ONCALL_API_TOKEN", "")
    if not base or not token:
        raise RuntimeError(
            "ONCALL_API_URL and ONCALL_API_TOKEN must be set - the schedule lives in the "
            "on-call Worker now (see README, 'Changing the schedule from Slack')."
        )
    resp = requests.get(
        f"{base}/api/schedule",
        headers={"Authorization": f"Bearer {token}"},
        params={"from": week_start.isoformat(), "weeks": weeks},
        timeout=10,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"On-call Worker returned HTTP {resp.status_code}: {resp.text[:200]}")

    result = []
    for week in resp.json()["weeks"]:
        if not week.get("slack_user_id"):
            raise RuntimeError(f"Nobody is on call for the week of {week['week_start']} - fix it with /oncall.")
        result.append({"name": week["name"], "slack_user_id": week["slack_user_id"]})
    if len(result) != weeks:
        raise RuntimeError(f"On-call Worker returned {len(result)} weeks, expected {weeks}")
    return result


def get_person_for_week(week_start):
    """Who is on call for the week beginning `week_start` (a Monday)."""
    return _fetch_schedule(week_start, 1)[0]


def get_current_and_next(day):
    """(current_person, next_person) for the week containing `day`."""
    current, nxt = _fetch_schedule(get_week_start(day), 2)
    return current, nxt
