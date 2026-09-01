"""
Single source of truth for the on-call rotation.

Both post_oncall.py and oncall_reminder.py import from here, so a team
change or an override only ever needs editing in one place.
"""
from datetime import date, timedelta

# Where the roster comes from.
#
# Set ONCALL_USERGROUP to a Slack user group handle (e.g. "tech-support-oncall")
# and the rotation is read live from that group on every run - people join or
# leave the rotation by being added to / removed from the group in Slack, with
# no code change and no deploy. Members are ordered by Slack user ID so the
# rotation is reproducible; see slack_utils.get_usergroup_members().
#
# Leave it as None to use the static TEAM list below instead.
#
# Trade-off worth knowing: the user group makes the roster one more thing
# fetched at runtime, so a Slack outage means the run fails and retries later
# rather than posting from a list baked into the repo. The catch-up gate makes
# that a delay, not a miss.
ONCALL_USERGROUP = None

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


def resolve_team(token=None):
    """
    The roster to rotate through: the Slack user group when ONCALL_USERGROUP
    is set (and a token is available), otherwise the static TEAM list.
    """
    if ONCALL_USERGROUP and token:
        from slack_utils import get_usergroup_members

        return get_usergroup_members(token, ONCALL_USERGROUP)
    return TEAM


def find_person_by_id(slack_user_id, team=None):
    for person in team or TEAM:
        if person["slack_user_id"] == slack_user_id:
            return person
    # Override points at someone not in the roster - surface it rather than
    # silently posting an unresolvable mention.
    raise ValueError(
        f"Override references unknown slack_user_id {slack_user_id!r}. "
        f"Add them to the roster or correct the override."
    )


def get_person_for_week(week_start, team=None):
    """
    Who is on call for the week beginning `week_start` (a Monday).
    Overrides take precedence over the normal rotation.
    """
    team = team or TEAM
    for override in OVERRIDES:
        if override["week_start"] == week_start:
            return find_person_by_id(override["slack_user_id"], team)

    weeks_elapsed = (week_start - ROTATION_START).days // 7
    return team[weeks_elapsed % len(team)]


def get_current_and_next(day, team=None):
    """(current_person, next_person) for the week containing `day`."""
    team = team or TEAM
    week_start = get_week_start(day)
    next_week_start = week_start + timedelta(days=7)
    return (
        get_person_for_week(week_start, team),
        get_person_for_week(next_week_start, team),
    )
