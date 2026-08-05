import os
import requests
from datetime import date

TEAM = [
    {"name": "Alice", "slack_user_id": "U012ABC3DEF"},
    {"name": "Bilal", "slack_user_id": "U045GHI6JKL"},
    {"name": "Sara",  "slack_user_id": "U078MNO9PQR"},
]
ROTATION_START = date(2026, 8, 3)
CHANNEL = "#tech-support"

def get_current_oncall():
    weeks_elapsed = (date.today() - ROTATION_START).days // 7
    index = weeks_elapsed % len(TEAM)
    prev_index = (index - 1) % len(TEAM)
    return TEAM[index], TEAM[prev_index]

def main():
    token = os.environ["SLACK_BOT_TOKEN"]
    current, previous = get_current_oncall()
    text = (
        f":rotating_light: *This week's on-call:* <@{current['slack_user_id']}>\n"
        f"_Last week: {previous['name']}_"
    )
    resp = requests.post(
        "https://slack.com/api/chat.postMessage",
        headers={"Authorization": f"Bearer {token}"},
        json={"channel": CHANNEL, "text": text},
        timeout=10
    )
    result = resp.json()
    if not result.get("ok"):
        raise Exception(f"Slack API error: {result.get('error')}")
    print("Posted successfully")

if __name__ == "__main__":
    main()
