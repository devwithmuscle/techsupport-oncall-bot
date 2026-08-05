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
CHANNEL = "#tech-support"
LOCAL_TZ = "Asia/Beirut"
TARGET_LOCAL_HOUR = 7  # 07:00 local time


def is_correct_local_time():
    local_now = datetime.now(ZoneInfo(LOCAL_TZ))
    return local_now.hour == TARGET_LOCAL_HOUR


def get_week_index(today):
    weeks_elapsed = (today - ROTATION_START).days // 7
    return weeks_elapsed % len(TEAM)


def get_week_range(today):
    weeks_elapsed = (today - ROTATION_START).days // 7
    week_start = ROTATION_START + timedelta(weeks=weeks_elapsed)
    week_end = week_start + timedelta(days=6)
    return week_start, week_end


def build_message(today):
    idx = get_week_index(today)
    current = TEAM[idx]
    nxt = TEAM[(idx + 1) % len(TEAM)]
    week_start, week_end = get_week_range(today)
    week_num = (today - ROTATION_START).days // 7 + 1

    return (
        f"<!channel> :rotating_light: *Tech Support On-Call - Week {week_num}*\n"
        f"*{week_start.strftime('%b %d')} - {week_end.strftime('%b %d')}*\n\n"
        f"On call this week: <@{current['slack_user_id']}>\n"
        f"On call next week: {nxt['name']}"
    )


def post_to_slack(token, text):
    resp = requests.post(
        "https://slack.com/api/chat.postMessage",
        headers={"Authorization": f"Bearer {token}"},
        json={"channel": CHANNEL, "text": text},
        timeout=10,
    )
    result = resp.json()
    if not result.get("ok"):
        raise Exception(f"Slack API error: {result.get('error')}")


def main():
    is_manual_run = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"

    if not is_manual_run and not is_correct_local_time():
        local_now = datetime.now(ZoneInfo(LOCAL_TZ))
        print(f"Not {TARGET_LOCAL_HOUR}:00 {LOCAL_TZ} yet (currently {local_now.strftime('%H:%M %Z')}), skipping.")
        return

    if is_manual_run:
        print("Manual trigger detected - posting immediately, skipping time gate.")

    token = os.environ["SLACK_BOT_TOKEN"]
    today = date.today()
    text = build_message(today)
    post_to_slack(token, text)
    print("Posted successfully")


if __name__ == "__main__":
    main()
