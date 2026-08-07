import os
import requests
from datetime import date, datetime
from zoneinfo import ZoneInfo

from oncall_config import (
    LOCAL_TZ,
    get_current_and_next,
    get_week_range,
)

CHANNEL = "#tech-support"
TARGET_LOCAL_HOUR = 7  # 07:00 local time on Monday


def is_correct_local_time():
    """
    True only during the target local hour. Uses the real timezone
    database so the Beirut DST transitions (last Sunday of March /
    last Sunday of October) are handled without a hardcoded UTC offset.
    """
    local_now = datetime.now(ZoneInfo(LOCAL_TZ))
    return local_now.hour == TARGET_LOCAL_HOUR


def already_posted_this_week(token, today):
    """
    Checks the channel's recent history for a message this bot already
    sent for the current rotation week, so a delayed cron run (GitHub's
    `schedule` trigger is best-effort and can land late) doesn't produce
    a duplicate post when the hourly check catches it on a later pass.
    """
    week_start, _ = get_week_range(today)
    iso_week = week_start.isocalendar().week
    marker = f"Week {iso_week}"

    resp = requests.get(
        "https://slack.com/api/conversations.history",
        headers={"Authorization": f"Bearer {token}"},
        params={"channel": CHANNEL, "limit": 20},
        timeout=10,
    )
    result = resp.json()
    if not result.get("ok"):
        # If we can't check, fail open rather than silently skip a real post -
        # a rare duplicate is a smaller problem than a rare silent gap.
        print(f"Warning: could not check history ({result.get('error')}), proceeding.")
        return False

    for msg in result.get("messages", []):
        if marker in msg.get("text", ""):
            return True
    return False


def build_message(today):
    current, nxt = get_current_and_next(today)
    week_start, week_end = get_week_range(today)
    iso_week = week_start.isocalendar().week

    return (
        f"<!channel>\n"
        f":calendar: *Tech Support On-Call Schedule - Week {iso_week}*\n"
        f"{week_start.strftime('%A, %b %d')} - {week_end.strftime('%A, %b %d')}\n"
        f"\n"
        f"This week: <@{current['slack_user_id']}>\n"
        f"Next week: {nxt['name']}"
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
    # Manual runs (workflow_dispatch) post immediately so testing does not
    # require waiting for the exact local hour. Only the real scheduled
    # Monday trigger respects the local-time gate.
    is_manual_run = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    today = date.today()
    token = os.environ["SLACK_BOT_TOKEN"]

    if not is_manual_run:
        if not is_correct_local_time():
            local_now = datetime.now(ZoneInfo(LOCAL_TZ))
            print(f"Not {TARGET_LOCAL_HOUR}:00 {LOCAL_TZ} yet (currently {local_now.strftime('%H:%M %Z')}), skipping.")
            return
        if already_posted_this_week(token, today):
            print("Already posted for this rotation week, skipping duplicate.")
            return
    else:
        print("Manual trigger detected - posting immediately, skipping time gate.")

    post_to_slack(token, build_message(today))
    print("Posted successfully")


if __name__ == "__main__":
    main()
