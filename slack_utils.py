"""
Shared Slack helpers for post_oncall.py and oncall_reminder.py.

Both scripts run on the same pattern: GitHub's `schedule` trigger is
best-effort and can fire late or repeat across an hourly retry window, so
each script gates on the exact local target hour and checks recent channel
history for a marker it already sent before posting again.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import requests


def is_target_local_hour(local_tz, target_hour):
    """True only during the target local hour (handles DST via zoneinfo)."""
    local_now = datetime.now(ZoneInfo(local_tz))
    return local_now.hour == target_hour


def week_marker(week_start):
    """
    The de-dup marker embedded in every message this bot sends, e.g.
    "Week 33-2026". Both post_oncall.py and oncall_reminder.py build this
    from the Monday of the relevant rotation week, then pass it straight
    through to already_announced() to check for a duplicate before posting.

    Includes the ISO year (not just the week number) so a rotation week
    isn't mistaken for the same week number in a different year.
    """
    iso = week_start.isocalendar()
    return f"Week {iso.week}-{iso.year}"


def already_announced(token, channel_id, marker, limit=20):
    """
    Checks a channel/DM's recent history for `marker`, so a delayed or
    repeated cron run doesn't send a duplicate message.

    Fails open (returns False) if the history can't be checked - a rare
    duplicate is a smaller problem than a rare silent gap.
    """
    resp = requests.get(
        "https://slack.com/api/conversations.history",
        headers={"Authorization": f"Bearer {token}"},
        params={"channel": channel_id, "limit": limit},
        timeout=10,
    )
    result = resp.json()
    if not result.get("ok"):
        print(f"Warning: could not check history ({result.get('error')}), proceeding.")
        return False

    return any(marker in msg.get("text", "") for msg in result.get("messages", []))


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


def post_message(token, channel_id, text):
    resp = requests.post(
        "https://slack.com/api/chat.postMessage",
        headers={"Authorization": f"Bearer {token}"},
        json={"channel": channel_id, "text": text},
        timeout=10,
    )
    result = resp.json()
    if not result.get("ok"):
        raise Exception(f"Slack API error: {result.get('error')}")


def resolve_channel_id(token, channel_name):
    """
    Resolves a channel name (e.g. "#tech-support") to its Slack channel ID.

    conversations.setTopic requires an ID - unlike chat.postMessage and
    conversations.history, it has no "#name" fallback.
    """
    target = channel_name.lstrip("#")
    cursor = None
    while True:
        params = {"types": "public_channel,private_channel", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        resp = requests.get(
            "https://slack.com/api/conversations.list",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            timeout=10,
        )
        result = resp.json()
        if not result.get("ok"):
            raise Exception(f"Slack API error listing channels: {result.get('error')}")

        for channel in result.get("channels", []):
            if channel.get("name") == target:
                return channel["id"]

        cursor = result.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            raise Exception(f"Channel {channel_name!r} not found via conversations.list")


def set_channel_topic(token, channel_id, topic):
    resp = requests.post(
        "https://slack.com/api/conversations.setTopic",
        headers={"Authorization": f"Bearer {token}"},
        json={"channel": channel_id, "topic": topic},
        timeout=10,
    )
    result = resp.json()
    if not result.get("ok"):
        raise Exception(f"Slack API error setting topic: {result.get('error')}")
