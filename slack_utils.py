"""
Shared Slack helpers for post_oncall.py and oncall_reminder.py.

Both scripts run on the same pattern: GitHub's `schedule` trigger is
best-effort - it can fire late, get skipped entirely during periods of high
load, or (as observed 2026-08-31) drop every attempt in a scheduled window
and only fire once, hours later. There is no GitHub-side retry or backfill
for a missed schedule, so each script runs every 3 hours, every day, and instead of
gating on an exact local hour it gates on "has the target moment already
passed", then checks recent channel history for a marker it already sent
before posting. That combination means any run that actually executes -
whenever it executes, even a day or more late - catches up and posts,
instead of silently skipping forever because it missed one exact hour.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import requests


def local_now(local_tz):
    """Current time in the given local timezone."""
    return datetime.now(ZoneInfo(local_tz))


def is_due(local_tz, target_local_dt):
    """
    True once local time has reached or passed target_local_dt (a naive
    datetime interpreted in local_tz).

    Stays true on every run after the target moment - the caller's own
    already_announced() dedup check is what stops a repeat post, not this
    gate. That's what makes a late or fully-missed scheduled run self-heal
    on the next run that actually executes, rather than requiring the run to
    land in one exact hour.
    """
    return local_now(local_tz) >= target_local_dt.replace(tzinfo=ZoneInfo(local_tz))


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


def already_announced(token, channel_id, marker, since):
    """
    Checks a channel/DM's history since `since` (a timezone-aware datetime -
    typically the gate's own target_moment, so this scans exactly the window
    in which our own post could exist) for `marker`, paginating through all
    of it rather than a fixed-size page.

    A fixed page (e.g. "last 20 messages") stops being a reliable proxy for
    "did I already post this" once the due window can stay open for up to a
    week: a busy channel can scroll the marker off page 1 well within that
    time, already_announced() then wrongly says "no", and the caller reposts
    - every subsequent scheduled run, for as long as the channel stays busy.
    Anchoring to `since` instead of a page count keeps the scan correct
    regardless of channel volume.

    `channel_id` must be a real Slack ID (C.../D...), NOT a "#name" -
    conversations.history has no name fallback (unlike chat.postMessage).
    Callers holding a name must resolve it first via resolve_channel_id().

    RAISES rather than failing open if the history can't be checked. This
    used to return False ("proceed and post"), which was a defensible
    trade-off when the due window was a single exact hour: a broken check
    could at worst cause one duplicate. Under the catch-up design the window
    stays open for up to a week across many scheduled runs, so failing open
    means posting *every run* until the underlying error is fixed - which is
    exactly what happened on 2026-09-01, when a "#name" passed here returned
    channel_not_found on every run. Failing loudly instead means the run
    fails, GitHub emails repo admins about the failed run, and the next
    scheduled run retries - so a transient error costs a few hours' delay
    rather than either spamming the channel or silently skipping the week.
    """
    oldest = since.timestamp()
    cursor = None
    while True:
        params = {"channel": channel_id, "limit": 200, "oldest": oldest}
        if cursor:
            params["cursor"] = cursor
        resp = requests.get(
            "https://slack.com/api/conversations.history",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            timeout=10,
        )
        result = resp.json()
        if not result.get("ok"):
            # Slack returns `needed`/`provided` on missing_scope - surface them.
            # A token only carries the scopes it had when the app was installed,
            # so adding a scope in the app config without reinstalling leaves
            # `provided` stale, which is otherwise very confusing to debug.
            detail = ""
            if result.get("needed") or result.get("provided"):
                detail = (
                    f" needed={result.get('needed')!r} provided={result.get('provided')!r}"
                    f" - if `needed` is already ticked in the app config, the token"
                    f" predates it: reinstall the app and update SLACK_BOT_TOKEN."
                )
            raise Exception(
                f"Slack API error checking history for duplicates: {result.get('error')}.{detail} "
                f"Refusing to post without a working duplicate check "
                f"(channel_id={channel_id!r} - must be an ID, not a #name)."
            )

        if any(marker in msg.get("text", "") for msg in result.get("messages", [])):
            return True

        cursor = result.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            return False


def due_and_unannounced(token, local_tz, target_local_dt, channel_id, marker):
    """
    True only if target_local_dt has passed and `marker` hasn't been posted
    to channel_id since then.

    Both post_oncall.py and oncall_reminder.py want exactly this combined
    check - centralizing it here means a future fix to the gate (like the
    catch-up logic itself) only has to happen in one place. Duplicated logic
    across the two scripts is exactly where the Fri->Mon catch-up gap hid
    before it was caught in review.
    """
    if not is_due(local_tz, target_local_dt):
        return False
    since = target_local_dt.replace(tzinfo=ZoneInfo(local_tz))
    return not already_announced(token, channel_id, marker, since=since)


def _slack_get(token, method, params=None):
    resp = requests.get(
        f"https://slack.com/api/{method}",
        headers={"Authorization": f"Bearer {token}"},
        params=params or {},
        timeout=10,
    )
    result = resp.json()
    if not result.get("ok"):
        detail = ""
        if result.get("needed") or result.get("provided"):
            detail = f" needed={result.get('needed')!r} provided={result.get('provided')!r}"
        raise Exception(f"Slack API error ({method}): {result.get('error')}.{detail}")
    return result


def get_usergroup_members(token, handle):
    """
    Resolves a Slack user group handle (e.g. "tech-support-oncall", with or
    without a leading @) to a rotation roster:
    [{"name": ..., "slack_user_id": ...}, ...]

    Ordered by Slack user ID. The order has to come from somewhere
    deterministic - Slack user groups are an unordered set, and the order
    usergroups.users.list happens to return is not guaranteed stable - so
    sorting by ID means the rotation is reproducible from one run to the
    next. It also means a person keeps their slot when someone else's
    display name changes.

    Requires the `usergroups:read` and `users:read` bot scopes.
    """
    handle = handle.lstrip("@")

    groups = _slack_get(token, "usergroups.list")["usergroups"]
    match = next((g for g in groups if g.get("handle") == handle), None)
    if match is None:
        available = ", ".join(sorted(g.get("handle", "?") for g in groups)) or "(none)"
        raise Exception(
            f"Slack user group {handle!r} not found. Available handles: {available}"
        )

    user_ids = _slack_get(
        token, "usergroups.users.list", {"usergroup": match["id"]}
    ).get("users", [])
    if not user_ids:
        # Posting "nobody is on call" is worse than failing and retrying.
        raise Exception(
            f"Slack user group {handle!r} has no members - refusing to build an "
            f"empty rotation."
        )

    roster = []
    for user_id in sorted(user_ids):
        profile = _slack_get(token, "users.info", {"user": user_id})["user"]
        name = (
            profile.get("profile", {}).get("real_name")
            or profile.get("real_name")
            or profile.get("name")
            or user_id
        )
        roster.append({"name": name, "slack_user_id": user_id})
    return roster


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
