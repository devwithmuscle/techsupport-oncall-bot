import os
from datetime import datetime, time

from oncall_config import LOCAL_TZ, get_current_and_next, get_week_range
from slack_utils import (
    due_and_unannounced,
    local_now,
    post_message,
    resolve_channel_id,
    set_channel_topic,
    week_marker,
)

CHANNEL = "#tech-support"
TARGET_LOCAL_HOUR = 7  # 07:00 local time on Monday, or ASAP after if a run was missed


def build_message(today):
    current, nxt = get_current_and_next(today)
    week_start, week_end = get_week_range(today)

    # Deliberately no @channel/@here here - this posts every Monday and a
    # broad ping every week trains people to mute or ignore it. Tagging the
    # on-call person directly is enough; anyone else can check the channel.
    #
    # The trailing "_Week N-YYYY_" line is the dedup marker already_announced()
    # scans for - kept as plain visible text, just de-emphasized, so a human
    # reading raw message history can still see why a duplicate was or
    # wasn't sent instead of it looking like arbitrary noise in the headline.
    return (
        f":calendar: *Tech Support On-Call Schedule*\n"
        f"{week_start.strftime('%A, %b %d')} - {week_end.strftime('%A, %b %d')}\n"
        f"\n"
        f"This week: <@{current['slack_user_id']}>\n"
        f"Next week: {nxt['name']}\n"
        f"\n"
        f"_{week_marker(week_start)}_"
    )


def build_topic(today):
    current, _ = get_current_and_next(today)
    return f"On-call: {current['name']}"


def main():
    # Manual runs (workflow_dispatch) post immediately so testing does not
    # require waiting for the target moment. Scheduled runs (every 3 hours,
    # every day) respect the due-gate below and self-heal via due_and_unannounced().
    is_manual_run = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    today = local_now(LOCAL_TZ).date()
    token = os.environ["SLACK_BOT_TOKEN"]

    # Resolve "#tech-support" to a real channel ID up front. conversations.history
    # (the duplicate check) has no "#name" fallback - passing the name made every
    # check fail with channel_not_found, and the old fail-open behaviour then
    # posted anyway, on every scheduled run, all week (2026-09-01 incident).
    channel_id = resolve_channel_id(token, CHANNEL)

    if not is_manual_run:
        week_start, _ = get_week_range(today)
        target_moment = datetime.combine(week_start, time(TARGET_LOCAL_HOUR, 0))
        if not due_and_unannounced(token, LOCAL_TZ, target_moment, channel_id, week_marker(week_start)):
            print(f"Not due, or already posted for this rotation week ({target_moment} {LOCAL_TZ}), skipping.")
            return
    else:
        print("Manual trigger detected - posting immediately, skipping time gate.")

    post_message(token, channel_id, build_message(today))
    print("Posted successfully")

    try:
        set_channel_topic(token, channel_id, build_topic(today))
        print("Channel topic updated")
    except Exception as e:
        # Best-effort - a broken topic update should never fail the run or
        # mask the fact that the actual on-call post above went out fine.
        print(f"Warning: could not update channel topic ({e})")


if __name__ == "__main__":
    main()
