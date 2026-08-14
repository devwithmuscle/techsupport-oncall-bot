import os
from datetime import date

from oncall_config import LOCAL_TZ, get_current_and_next, get_week_range
from slack_utils import already_announced, is_target_local_hour, post_message

CHANNEL = "#tech-support"
TARGET_LOCAL_HOUR = 7  # 07:00 local time on Monday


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


def main():
    # Manual runs (workflow_dispatch) post immediately so testing does not
    # require waiting for the exact local hour. Only the real scheduled
    # Monday trigger respects the local-time gate.
    is_manual_run = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    today = date.today()
    token = os.environ["SLACK_BOT_TOKEN"]

    if not is_manual_run:
        if not is_target_local_hour(LOCAL_TZ, TARGET_LOCAL_HOUR):
            print(f"Not {TARGET_LOCAL_HOUR}:00 {LOCAL_TZ} yet, skipping.")
            return
        week_start, _ = get_week_range(today)
        marker = f"Week {week_start.isocalendar().week}"
        if already_announced(token, CHANNEL, marker):
            print("Already posted for this rotation week, skipping duplicate.")
            return
    else:
        print("Manual trigger detected - posting immediately, skipping time gate.")

    post_message(token, CHANNEL, build_message(today))
    print("Posted successfully")


if __name__ == "__main__":
    main()
