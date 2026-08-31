import os
from datetime import datetime, time

from oncall_config import LOCAL_TZ, get_current_and_next, get_week_range
from slack_utils import (
    already_announced,
    is_due,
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
    return (
        f":calendar: *Tech Support On-Call Schedule - {week_marker(week_start)}*\n"
        f"{week_start.strftime('%A, %b %d')} - {week_end.strftime('%A, %b %d')}\n"
        f"\n"
        f"This week: <@{current['slack_user_id']}>\n"
        f"Next week: {nxt['name']}"
    )


def build_topic(today):
    current, _ = get_current_and_next(today)
    return f"On-call: {current['name']}"


def main():
    # Manual runs (workflow_dispatch) post immediately so testing does not
    # require waiting for the target moment. Scheduled runs (hourly, every
    # day) respect the due-gate below and self-heal via already_announced().
    is_manual_run = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    today = local_now(LOCAL_TZ).date()
    token = os.environ["SLACK_BOT_TOKEN"]

    if not is_manual_run:
        week_start, _ = get_week_range(today)
        target_moment = datetime.combine(week_start, time(TARGET_LOCAL_HOUR, 0))
        if not is_due(LOCAL_TZ, target_moment):
            print(f"Not due until {target_moment} {LOCAL_TZ}, skipping.")
            return
        marker = week_marker(week_start)
        if already_announced(token, CHANNEL, marker):
            print("Already posted for this rotation week, skipping duplicate.")
            return
    else:
        print("Manual trigger detected - posting immediately, skipping time gate.")

    post_message(token, CHANNEL, build_message(today))
    print("Posted successfully")

    try:
        channel_id = resolve_channel_id(token, CHANNEL)
        set_channel_topic(token, channel_id, build_topic(today))
        print("Channel topic updated")
    except Exception as e:
        # Best-effort - a broken topic update should never fail the run or
        # mask the fact that the actual on-call post above went out fine.
        print(f"Warning: could not update channel topic ({e})")


if __name__ == "__main__":
    main()
