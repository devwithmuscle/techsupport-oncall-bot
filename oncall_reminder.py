import os
import requests
from datetime import date, timedelta, datetime
from zoneinfo import ZoneInfo

from oncall_config import LOCAL_TZ, get_person_for_week

TARGET_LOCAL_HOUR = 8  # 08:00 local time on Friday


def is_correct_local_time():
    local_now = datetime.now(ZoneInfo(LOCAL_TZ))
    return local_now.hour == TARGET_LOCAL_HOUR


def get_next_monday(today):
    days_ahead = (7 - today.weekday()) % 7
    days_ahead = days_ahead if days_ahead != 0 else 7
    return today + timedelta(days=days_ahead)


def already_sent_this_week(token, channel_id, upcoming_monday):
    """
    Checks this DM thread's recent history for a reminder already sent
    for the given upcoming week, so a delayed cron run doesn't send a
    duplicate DM when the hourly check catches it on a later pass.
    """
    iso_week = upcoming_monday.isocalendar().week
    marker = f"Week {iso_week}"

    resp = requests.get(
        "https://slack.com/api/conversations.history",
        headers={"Authorization": f"Bearer {token}"},
        params={"channel": channel_id, "limit": 10},
        timeout=10,
    )
    result = resp.json()
    if not result.get("ok"):
        print(f"Warning: could not check DM history ({result.get('error')}), proceeding.")
        return False

    for msg in result.get("messages", []):
        if marker in msg.get("text", ""):
            return True
    return False


def open_dm(token, user_id):
    resp = requests.post(
        "https://slack.com/api/conversations.open",
        headers={"Authorization": f"Bearer {token}"},
        json={"users": user_id},
        timeout=10,
    )
    result = resp.json()
    if not result.get("ok"):
        raise Exception(f"Slack API error opening DM: {result.get('error')}")
    return result["channel"]["id"]


def send_dm(token, channel_id, text):
    resp = requests.post(
        "https://slack.com/api/chat.postMessage",
        headers={"Authorization": f"Bearer {token}"},
        json={"channel": channel_id, "text": text},
        timeout=10,
    )
    result = resp.json()
    if not result.get("ok"):
        raise Exception(f"Slack API error sending DM: {result.get('error')}")


def build_message(upcoming_monday, upcoming_sunday):
    iso_week = upcoming_monday.isocalendar().week
    return (
        f":calendar: *Tech Support On-Call Schedule - Week {iso_week}*\n"
        f"{upcoming_monday.strftime('%A, %b %d')} - {upcoming_sunday.strftime('%A, %b %d')}\n"
        f"\n"
        f"You're on call starting Monday."
    )


def main():
    is_manual_run = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    token = os.environ["SLACK_BOT_TOKEN"]
    today = date.today()

    upcoming_monday = get_next_monday(today)
    upcoming_sunday = upcoming_monday + timedelta(days=6)
    person = get_person_for_week(upcoming_monday)
    dm_channel = open_dm(token, person["slack_user_id"])

    if not is_manual_run:
        if not is_correct_local_time():
            local_now = datetime.now(ZoneInfo(LOCAL_TZ))
            print(f"Not {TARGET_LOCAL_HOUR}:00 {LOCAL_TZ} yet (currently {local_now.strftime('%H:%M %Z')}), skipping.")
            return
        if already_sent_this_week(token, dm_channel, upcoming_monday):
            print("Already sent reminder for this upcoming week, skipping duplicate.")
            return
    else:
        print("Manual trigger detected - sending immediately, skipping time gate.")

    send_dm(token, dm_channel, build_message(upcoming_monday, upcoming_sunday))
    print(f"DM sent to {person['name']}")


if __name__ == "__main__":
    main()
