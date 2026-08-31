import os
from datetime import datetime, time, timedelta

from oncall_config import LOCAL_TZ, get_person_for_week
from slack_utils import already_announced, is_due, local_now, open_dm, post_message, week_marker

TARGET_LOCAL_HOUR = 8  # 08:00 local time on Friday, or ASAP after if a run was missed


def get_next_monday(today):
    days_ahead = (7 - today.weekday()) % 7
    days_ahead = days_ahead if days_ahead != 0 else 7
    return today + timedelta(days=days_ahead)


def build_message(upcoming_monday, upcoming_sunday):
    return (
        f":calendar: *Tech Support On-Call Schedule - {week_marker(upcoming_monday)}*\n"
        f"{upcoming_monday.strftime('%A, %b %d')} - {upcoming_sunday.strftime('%A, %b %d')}\n"
        f"\n"
        f"You're on call starting Monday."
    )


def main():
    is_manual_run = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    token = os.environ["SLACK_BOT_TOKEN"]
    today = local_now(LOCAL_TZ).date()

    upcoming_monday = get_next_monday(today)
    upcoming_sunday = upcoming_monday + timedelta(days=6)
    person = get_person_for_week(upcoming_monday)
    dm_channel = open_dm(token, person["slack_user_id"])

    if not is_manual_run:
        target_friday = upcoming_monday - timedelta(days=3)
        target_moment = datetime.combine(target_friday, time(TARGET_LOCAL_HOUR, 0))
        if not is_due(LOCAL_TZ, target_moment):
            print(f"Not due until {target_moment} {LOCAL_TZ}, skipping.")
            return
        marker = week_marker(upcoming_monday)
        if already_announced(token, dm_channel, marker, limit=10):
            print("Already sent reminder for this upcoming week, skipping duplicate.")
            return
    else:
        print("Manual trigger detected - sending immediately, skipping time gate.")

    post_message(token, dm_channel, build_message(upcoming_monday, upcoming_sunday))
    print(f"DM sent to {person['name']}")


if __name__ == "__main__":
    main()
