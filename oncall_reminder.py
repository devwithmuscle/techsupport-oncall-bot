import os
import requests
from datetime import date, timedelta, datetime
from zoneinfo import ZoneInfo

TEAM = [
    {"name": "Ralph Rizk",         "slack_user_id": "U0A9K9QTY2X"},
    {"name": "Ahmad Abdel Sater",  "slack_user_id": "U0ACRNBP04R"},
    {"name": "Hussein Yassine",    "slack_user_id": "U09G7RFKQDN"},
]
ROTATION_START = date(2026, 8, 3)  # Monday - Ralph's week, week 1
LOCAL_TZ = "Asia/Beirut"
TARGET_LOCAL_HOUR = 14  # 14:00 local time on Friday


def is_correct_local_time():
    local_now = datetime.now(ZoneInfo(LOCAL_TZ))
    return local_now.hour == TARGET_LOCAL_HOUR


def get_next_monday(today):
    days_ahead = (7 - today.weekday()) % 7
    days_ahead = days_ahead if days_ahead != 0 else 7
    return today + timedelta(days=days_ahead)


def get_person_for_week(week_monday):
    weeks_elapsed = (week_monday - ROTATION_START).days // 7
    return TEAM[weeks_elapsed % len(TEAM)]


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


def main():
    if not is_correct_local_time():
        local_now = datetime.now(ZoneInfo(LOCAL_TZ))
        print(f"Not {TARGET_LOCAL_HOUR}:00 {LOCAL_TZ} yet (currently {local_now.strftime('%H:%M %Z')}), skipping.")
        return

    token = os.environ["SLACK_BOT_TOKEN"]
    today = date.today()

    upcoming_monday = get_next_monday(today)
    upcoming_sunday = upcoming_monday + timedelta(days=6)
    person = get_person_for_week(upcoming_monday)

    dm_channel = open_dm(token, person["slack_user_id"])
    text = (
        f":wave: Heads up - you're on call for tech support next week "
        f"({upcoming_monday.strftime('%b %d')} - {upcoming_sunday.strftime('%b %d')})."
    )
    send_dm(token, dm_channel, text)
    print(f"DM sent to {person['name']}")


if __name__ == "__main__":
    main()
