import os
from datetime import datetime, time, timedelta

from oncall_config import LOCAL_TZ, get_person_for_week, get_week_start, resolve_team
from slack_utils import due_and_unannounced, local_now, open_dm, post_message, week_marker

TARGET_LOCAL_HOUR = 8  # 08:00 local time on Friday, or ASAP after if a run was missed


def get_next_monday(today):
    days_ahead = (7 - today.weekday()) % 7
    days_ahead = days_ahead if days_ahead != 0 else 7
    return today + timedelta(days=days_ahead)


def build_message(upcoming_monday, upcoming_sunday):
    # See post_oncall.py's build_message for why the marker is a
    # de-emphasized trailing line rather than baked into the headline.
    return (
        f":calendar: *Tech Support On-Call Schedule*\n"
        f"{upcoming_monday.strftime('%A, %b %d')} - {upcoming_sunday.strftime('%A, %b %d')}\n"
        f"\n"
        f"You're on call starting Monday.\n"
        f"\n"
        f"_{week_marker(upcoming_monday)}_"
    )


def send_reminder_for(token, target_monday, target_moment, team=None):
    """Sends target_monday's reminder unless it's not due yet or was already sent."""
    marker = week_marker(target_monday)
    person = get_person_for_week(target_monday, team)
    dm_channel = open_dm(token, person["slack_user_id"])
    if not due_and_unannounced(token, LOCAL_TZ, target_moment, dm_channel, marker):
        return False
    upcoming_sunday = target_monday + timedelta(days=6)
    post_message(token, dm_channel, build_message(target_monday, upcoming_sunday))
    print(f"DM sent to {person['name']} for {marker}")
    return True


def main():
    # See post_oncall.py: workflow_dispatch is a routine trigger now (an
    # external cron service fires it punctually, unlike GitHub's own
    # best-effort schedule), so dispatched runs still respect the due and
    # duplicate checks. Only an explicit force:true skips them.
    is_forced = os.environ.get("FORCE_POST") == "true"
    token = os.environ["SLACK_BOT_TOKEN"]
    today = local_now(LOCAL_TZ).date()

    # Unlike post_oncall.py, this can't defer resolving the roster until after
    # the gate: it needs to know who's on call to find the DM to check in the
    # first place.
    team = resolve_team(token)

    if is_forced:
        print("force=true - sending immediately, skipping the due and duplicate checks.")
        target_monday = get_next_monday(today)
        person = get_person_for_week(target_monday, team)
        dm_channel = open_dm(token, person["slack_user_id"])
        upcoming_sunday = target_monday + timedelta(days=6)
        post_message(token, dm_channel, build_message(target_monday, upcoming_sunday))
        print(f"DM sent to {person['name']}")
        return

    # A pending reminder can be for one of two weeks on any given day:
    #  - this week's own reminder, if its trigger Friday (always in the
    #    past by the time we're inside this week, even on a Monday) never
    #    fired - without this, the moment the target week's Monday arrives,
    #    get_next_monday() jumps to the *following* week and that reminder
    #    is lost for good, even though the on-call handoff is happening
    #    that very day.
    #  - next week's reminder, once this week's Friday target has arrived.
    # Check the older one first so a multi-week gap catches up in order.
    this_week_monday = get_week_start(today)
    for candidate_monday in (this_week_monday, this_week_monday + timedelta(days=7)):
        target_friday = candidate_monday - timedelta(days=3)
        target_moment = datetime.combine(target_friday, time(TARGET_LOCAL_HOUR, 0))
        if send_reminder_for(token, candidate_monday, target_moment, team):
            return
    print("Nothing due, skipping.")


if __name__ == "__main__":
    main()
