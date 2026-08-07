"""
Single source of truth for the on-call rotation.

Both post_oncall.py and oncall_reminder.py import from here, so a team
change or an override only ever needs editing in one place.
"""
from datetime import date, timedelta

TEAM = [
    {"name": "Ralph Rizk",         "slack_user_id": "U0A9K9QTY2X"},
    {"name": "Ahmad Abdel Sater",  "slack_user_id": "U0ACRNBP04R"},
    {"name": "Hussein Yassine",    "slack_user_id": "U09G7RFKQDN"},
]

ROTATION_START = date(2026, 8, 3)  # Monday - Ralph's week

# Manual overrides for PTO, swaps, or one-off cover.
# week_start MUST be the Monday of the week being overridden.
# Example:
#   {"week_start": date(2026, 8, 17), "slack_user_id": "U0A9K9QTY2X"},
OVERRIDES = [
]

LOCAL_TZ = "Asia/Beirut"


def get_week_start(day):
    """Monday of the rotation week containing `day`."""
    weeks_elapsed = (day - ROTATION_START).days // 7
    return ROTATION_START + timedelta(weeks=weeks_elapsed)


def get_week_range(day):
    """(Monday, Sunday) of the rotation week containing `day`."""
    week_start = get_week_start(day)
    return week_start, week_start + timedelta(days=6)


def find_person_by_id(slack_user_id):
    for person in TEAM:
        if person["slack_user_id"] == slack_user_id:
            return person
    # Override points at someone not in TEAM - surface it rather than
    # silently posting an unresolvable mention.
    raise ValueError(
        f"Override references unknown slack_user_id {slack_user_id!r}. "
        f"Add them to TEAM or correct the override."
    )


def get_person_for_week(week_start):
    """
    Who is on call for the week beginning `week_start` (a Monday).
    Overrides take precedence over the normal rotation.
    """
    for override in OVERRIDES:
        if override["week_start"] == week_start:
            return find_person_by_id(override["slack_user_id"])

    weeks_elapsed = (week_start - ROTATION_START).days // 7
    return TEAM[weeks_elapsed % len(TEAM)]


def get_current_and_next(day):
    """(current_person, next_person) for the week containing `day`."""
    week_start = get_week_start(day)
    next_week_start = week_start + timedelta(days=7)
    return get_person_for_week(week_start), get_person_for_week(next_week_start)
