# techsupport-oncall-bot

A serverless Slack bot, built entirely on GitHub Actions, that runs the tech
support on-call rotation for a 3-person team:

- **Monday 07:00 (Asia/Beirut)**: posts the week's on-call schedule to
  `#tech-support` and sets the channel topic to `On-call: <name>`.
- **Friday 08:00 (Asia/Beirut)**: DMs the person going on call *next* week a
  heads-up.

There's no server, database or hosting to manage. The rotation lives in one
Python file ([`oncall_config.py`](oncall_config.py)). Everything else is two
small scripts that GitHub Actions runs on a schedule, and they talk directly
to the Slack Web API. Nothing is stored between runs: who is on call is
worked out from the calendar, and "did I already post this?" is answered by
reading Slack's own message history.

## Table of contents

- [Current rotation](#current-rotation)
- [Quick reference: common tasks](#quick-reference-common-tasks)
- [How it works](#how-it-works)
  - [Architecture](#architecture)
  - [A week in the life of the bot](#a-week-in-the-life-of-the-bot)
  - [How the on-call person is calculated](#how-the-on-call-person-is-calculated)
- [Rotation configuration](#rotation-configuration)
- [Changing the rotation (runbook)](#changing-the-rotation-runbook)
  - [One-off swap or cover (PTO, travel, sickness)](#one-off-swap-or-cover-pto-travel-sickness)
  - [Permanently changing the order](#permanently-changing-the-order)
  - [Adding or removing a person](#adding-or-removing-a-person)
  - [Changing the rotation mid-week](#changing-the-rotation-mid-week)
  - [Previewing the schedule before you merge](#previewing-the-schedule-before-you-merge)
  - [Changing the post times, channel or timezone](#changing-the-post-times-channel-or-timezone)
- [Code reference](#code-reference)
- [Why it's built this way (the reliability design)](#why-its-built-this-way-the-reliability-design)
- [Scheduling and the external cron trigger](#scheduling-and-the-external-cron-trigger)
- [Setup from scratch](#setup-from-scratch)
- [Running locally and testing](#running-locally-and-testing)
- [Manually triggering a run](#manually-triggering-a-run)
- [Message format](#message-format)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Contributing](#contributing)
- [History](#history)

## Current rotation

The order is **Ralph → Hussein → Ahmad**, repeating weekly, anchored so that
Ralph has the week of **Monday 2026-09-28**.

| Week (Mon – Sun) | On call |
|---|---|
| 2026-09-28 – 10-04 | Ralph Rizk |
| 2026-10-05 – 10-11 | Hussein Yassine |
| 2026-10-12 – 10-18 | Ahmad Abdel Sater |
| 2026-10-19 – 10-25 | Ralph Rizk |
| 2026-10-26 – 11-01 | Hussein Yassine |
| 2026-11-02 – 11-08 | Ahmad Abdel Sater |

This table is a snapshot for humans. The code is the source of truth. To see
the live schedule, including any overrides, run the
[preview one-liner](#previewing-the-schedule-before-you-merge).

## Quick reference: common tasks

| I want to… | Do this |
|---|---|
| Swap one week (PTO, travel) | Add an entry to `OVERRIDES` in `oncall_config.py`. See [one-off swap](#one-off-swap-or-cover-pto-travel-sickness) |
| Change the order for good | Reorder `TEAM` **and** set `ROTATION_START`. See [permanently changing the order](#permanently-changing-the-order) |
| Add or remove someone | Edit `TEAM` and re-anchor. See [adding or removing a person](#adding-or-removing-a-person) |
| See who's on call for the next N weeks | Run the [preview one-liner](#previewing-the-schedule-before-you-merge) |
| Re-send this week's channel post after a change | `gh workflow run oncall.yml -f force=true` (creates a second post, which is intended here) |
| Check why a message didn't go out | Read the workflow's run log in the Actions tab. See [troubleshooting](#troubleshooting) |
| Run the tests | `pip install -r requirements-dev.txt && pytest -q` |
| Rotate the GitHub token used by cron-job.org | See [If the token expires](#if-the-token-expires) |

## How it works

### Architecture

```mermaid
flowchart LR
    subgraph Triggers
        CJ["cron-job.org<br/>(primary, punctual)"]
        GS["GitHub schedule<br/>(backup, 05:00 + 11:00 UTC)"]
    end
    subgraph GHA["GitHub Actions"]
        W1["oncall.yml"] --> P1["post_oncall.py"]
        W2["oncall-reminder.yml"] --> P2["oncall_reminder.py"]
        P1 --> CFG["oncall_config.py<br/>(who is on call)"]
        P2 --> CFG
        P1 --> SU["slack_utils.py<br/>(due gate, dedup, Slack API)"]
        P2 --> SU
    end
    CJ -- "workflow_dispatch<br/>Mon 07:00 / Fri 08:00" --> W1
    CJ --> W2
    GS --> W1
    GS --> W2
    SU -- "chat.postMessage<br/>conversations.setTopic" --> CH["#tech-support"]
    SU -- "conversations.open<br/>chat.postMessage" --> DM["DM to next<br/>on-call person"]
    SU -- "conversations.history<br/>(duplicate check)" --> CH
    SU -- "conversations.history" --> DM
```

The repo has four workflows:

| Workflow | Script | Triggers | Does |
|---|---|---|---|
| [`oncall.yml`](.github/workflows/oncall.yml) ("Post weekly on-call") | `post_oncall.py` | cron-job.org dispatch (Mon 07:00), backup `schedule`, manual | Posts the schedule to `#tech-support` and sets the channel topic |
| [`oncall-reminder.yml`](.github/workflows/oncall-reminder.yml) ("DM upcoming on-call reminder") | `oncall_reminder.py` | cron-job.org dispatch (Fri 08:00), backup `schedule`, manual | DMs next week's on-call person |
| [`tests.yml`](.github/workflows/tests.yml) ("Tests") | `pytest -q` | every push and PR | Runs the test suite on Python 3.12 |
| [`keepalive.yml`](.github/workflows/keepalive.yml) ("Keepalive") | n/a | 03:00 UTC on the 1st of each month, manual | Commits a timestamp to `.keepalive` so GitHub doesn't disable the schedules after 60 days of inactivity |

Each Slack-facing workflow has **two independent triggers**:

1. **An external cron service (cron-job.org). This is the primary trigger
   and the one that fires on time.** It calls GitHub's `workflow_dispatch`
   API at the exact target time, and a dispatch runs almost immediately.
   GitHub's own `schedule` doesn't.
2. **GitHub's `schedule`, a twice-daily backup**, for when the external
   service is down or its token has expired.

Both triggers go through the same due check and duplicate check, so an extra
trigger from either one does nothing. Only a manual run with `force: true`
skips those checks.

### A week in the life of the bot

Using the current rotation as the example:

| When (Asia/Beirut) | What happens |
|---|---|
| **Fri 2026-10-02 08:00** | cron-job.org dispatches `oncall-reminder.yml`. The script works out that week 41 (Mon 10-05) belongs to Hussein, opens a DM with him, finds no `Week 41-2026` marker in that DM since Friday 08:00, and sends *"You're on call starting Monday."* |
| Fri–Sun, twice a day | The backup `schedule` runs both workflows. Each one sees its marker already in Slack history, or sees it isn't due yet, logs why and exits without posting. |
| **Mon 2026-10-05 07:00** | cron-job.org dispatches `oncall.yml`. The script works out Hussein is on call this week and Ahmad next, posts the schedule to `#tech-support` tagging `@Hussein`, and sets the topic to `On-call: Hussein Yassine`. |
| Mon–Sun, twice a day | Backup runs of `oncall.yml` find `Week 41-2026` in the channel since Monday 07:00 and exit. |

If a trigger is missed, whether the run is late, dropped, or the whole day
is skipped, the next run that does execute notices the message is **due and
not yet sent**, and sends it then. The message goes out late instead of not
at all.

### How the on-call person is calculated

There's no stored state. For any date:

1. `get_week_start(day)` finds the Monday of that rotation week, counting in
   whole weeks from `ROTATION_START`.
2. `get_person_for_week(monday)` checks `OVERRIDES` first. If that Monday is
   overridden, the override wins.
3. Otherwise it's `TEAM[weeks_since_ROTATION_START % len(TEAM)]`, a plain
   round-robin.

This has some consequences worth knowing:

- **Reordering `TEAM` or moving `ROTATION_START` re-computes every week**,
  past and future. Past weeks don't matter because the bot only ever
  looks at this week and next. Future weeks do, so treat any edit to either
  one as a schedule change.
- **Overrides are one week only.** They don't push anyone's later turns
  along. Someone who covers a week keeps their own normal week too. To swap
  two people, you need two overrides (see below).
- "Today" is always worked out in `LOCAL_TZ` (Asia/Beirut), not on the
  runner's UTC clock, so the Monday and Friday boundaries are local ones.

## Rotation configuration

[`oncall_config.py`](oncall_config.py) holds everything about who is on
call. It's the only file you'd normally edit.

```python
TEAM = [
    {"name": "Ralph Rizk",         "slack_user_id": "U0A9K9QTY2X"},  # 1
    {"name": "Hussein Yassine",    "slack_user_id": "U09G7RFKQDN"},  # 2
    {"name": "Ahmad Abdel Sater",  "slack_user_id": "U0ACRNBP04R"},  # 3
]

ROTATION_START = date(2026, 9, 28)  # Monday - Ralph's week (TEAM[0])

OVERRIDES = [
    # {"week_start": date(2026, 8, 17), "slack_user_id": "U0A9K9QTY2X"},
]

LOCAL_TZ = "Asia/Beirut"
```

| Setting | Meaning |
|---|---|
| `TEAM` | The rotation order. Position in the list *is* the order: #1 goes first, then #2, then #3, then back to #1. `name` is shown in the "Next week" line and the channel topic. `slack_user_id` (the `U…` member ID from the person's Slack profile → ⋮ → *Copy member ID*) is used for the `@mention` and the DM. |
| `ROTATION_START` | A Monday on which `TEAM[0]` is on call. Every other week is counted from here. It **must** be a Monday. |
| `OVERRIDES` | One-week exceptions. Each entry pins one `week_start` (that week's Monday) to one `slack_user_id` and beats the normal rotation for that week only. The ID must belong to someone in `TEAM`. An unknown ID raises an error rather than posting a broken `@mention`. |
| `LOCAL_TZ` | An IANA timezone name. Both scripts compute "today" and the target times in this zone, with DST handled by `zoneinfo`. |

The target times aren't in this file. `TARGET_LOCAL_HOUR` is set in each
script: 7 in `post_oncall.py` (Monday) and 8 in `oncall_reminder.py`
(Friday).

## Changing the rotation (runbook)

Every change goes through a PR. CI runs the tests, and the change takes
effect as soon as it's merged to `main`, because every run checks out `main`
fresh. There's no deploy step.

### One-off swap or cover (PTO, travel, sickness)

Use `OVERRIDES`, and leave `TEAM` and `ROTATION_START` alone. Example: Ahmad
can't do the week of 2026-10-12, so he swaps with Ralph, who has 2026-10-19:

```python
OVERRIDES = [
    {"week_start": date(2026, 10, 12), "slack_user_id": "U0A9K9QTY2X"},  # Ralph covers Ahmad
    {"week_start": date(2026, 10, 19), "slack_user_id": "U0ACRNBP04R"},  # Ahmad takes Ralph's week
]
```

- `week_start` must be the **Monday** of the week. Any other date won't
  match anything, and the override will be silently ignored.
- If it's only cover, with no swap back, add just the first entry.
- It's fine to delete old entries once their week has passed. They have no
  effect after that.
- Add a test (or extend `test_live_schedule_from_2026_09_28`) if you want CI
  to pin the result.

### Permanently changing the order

Reordering `TEAM` on its own re-assigns **every** upcoming week, and usually
someone's turn gets skipped or doubled. Decide which of these you want:

- **"Same weeks for everyone, just tidy the list."** Reorder `TEAM`, then
  move `ROTATION_START` by the right number of weeks so the live schedule
  doesn't change. The 2026-09-01 reorder did exactly this (commit
  `7662790`).
- **"Change who is on call from a given week."** Reorder `TEAM` into the new
  order and set `ROTATION_START` to the Monday on which `TEAM[0]` should
  start. That's what the current config does: Ralph was travelling the week
  of 2026-10-05, so from 2026-09-28 the order became Ralph → Hussein →
  Ahmad.

Either way, update `test_team_order_is_*` and the expected-weeks test in
[`test_oncall_config.py`](test_oncall_config.py) to the new schedule, then
[preview](#previewing-the-schedule-before-you-merge) it before merging.

### Adding or removing a person

1. Add or remove the entry in `TEAM`. Get the member ID from their Slack
   profile.
2. Set `ROTATION_START` to the Monday on which `TEAM[0]` should next be on
   call, then check the preview. A change to `len(TEAM)` changes the
   modulo, so the old anchor almost never gives the schedule you expect.
3. Remove any `OVERRIDES` entries that point at someone who has left. Those
   raise an error when their week comes round.
4. Make sure a new person is in `#tech-support` and has DMs with the bot
   allowed. Slack lets bots DM anyone in the workspace, so this is normally
   fine.

### Changing the rotation mid-week

The bot sends each message **once per rotation week** and uses the
`Week N-YYYY` marker to tell. A change merged partway through a week
behaves like this:

| Message | Already sent this week? | After you merge |
|---|---|---|
| Monday channel post and topic | Yes, with the old name | **Not re-sent automatically.** The marker for this week is already in the channel. Run `gh workflow run oncall.yml -f force=true` to post a corrected schedule and update the topic. |
| Friday DM for *this* week | Went to the old person | The new person hasn't had a DM with this week's marker, so the next scheduled run (08:00 or 14:00 Beirut) **DMs them automatically** ("You're on call starting Monday"). Nothing to do unless you want it sooner, in which case run `gh workflow run oncall-reminder.yml` with no `force`. |
| Friday DM for *next* week | Not yet | Goes to the right person on Friday as normal. |

Don't use `force` on the reminder workflow for this. A forced reminder
always targets *next* Monday, not the current week.

### Previewing the schedule before you merge

From the repo root:

```bash
python3 -c "import oncall_config as c, datetime as d; m=c.get_week_start(d.date.today()); [print(m+d.timedelta(weeks=i), c.get_person_for_week(m+d.timedelta(weeks=i))['name']) for i in range(8)]"
```

This prints the Monday and the on-call person for this week and the next
seven, overrides included. It needs no token and makes no Slack calls.

### Changing the post times, channel or timezone

Each of these is set in more than one place, so change all of them together:

| Change | Edit |
|---|---|
| Monday post time | `TARGET_LOCAL_HOUR` in `post_oncall.py`, **and** the cron-job.org job's schedule (plus `JOBS` in `scripts/setup_cron_jobs.py`) |
| Friday reminder time | `TARGET_LOCAL_HOUR` in `oncall_reminder.py`, **and** the cron-job.org job (plus `JOBS` in the setup script) |
| Reminder day (e.g. Thursday) | `target_friday = candidate_monday - timedelta(days=3)` in `oncall_reminder.py`, the cron job, and the `wday` in the setup script |
| Channel | `CHANNEL` in `post_oncall.py`. Invite the bot to the new channel. |
| Timezone | `LOCAL_TZ` in `oncall_config.py`, the cron-job.org job timezone, and `TIMEZONE` in the setup script |

If the script's target time is **later** than the cron job, the dispatch
arrives before the message is due and does nothing, so the message only
goes out on the next backup run, up to 18 hours late. If the script's target
is **earlier**, the message still goes out on time, when the cron job fires.
Keep the two the same.

## Code reference

| File | Contents |
|---|---|
| [`oncall_config.py`](oncall_config.py) | `TEAM`, `ROTATION_START`, `OVERRIDES`, `LOCAL_TZ`, and the rotation maths: `get_week_start`, `get_week_range`, `get_person_for_week`, `get_current_and_next`, `find_person_by_id` |
| [`post_oncall.py`](post_oncall.py) | `build_message(today)`, `build_topic(today)`, `main()`. Resolves `#tech-support` to an ID, runs the due and duplicate check against Monday 07:00, posts, then updates the topic. A topic failure only prints a warning and never fails the run. |
| [`oncall_reminder.py`](oncall_reminder.py) | `get_next_monday`, `build_message`, `send_reminder_for`, `main()`. Checks two candidate weeks per run, this week's Monday and then next week's, each against its own Friday 08:00, and sends the oldest one that's due. |
| [`slack_utils.py`](slack_utils.py) | Shared Slack and gate helpers:<br/>• `local_now(tz)`: the current time in the local zone<br/>• `is_due(tz, target)`: true once the target moment has passed, and stays true<br/>• `week_marker(monday)`: `"Week N-YYYY"` (ISO week and ISO year)<br/>• `already_announced(token, channel_id, marker, since)`: pages through `conversations.history` since `since`. **Raises** on any API error. It never assumes "not posted".<br/>• `due_and_unannounced(...)`: the combined gate both scripts use<br/>• `resolve_channel_id`, `open_dm`, `post_message`, `set_channel_topic`: thin Slack Web API wrappers that raise on `ok: false` |
| [`scripts/setup_cron_jobs.py`](scripts/setup_cron_jobs.py) | Creates both cron-job.org jobs through their API. Supports `--dry-run` and prints payloads with the token redacted. It's idempotent: jobs with an existing title are skipped. It retries cron-job.org's 429 rate limit. |
| `test_*.py` | pytest suite, one file per module. See [testing](#running-locally-and-testing). |
| `requirements.txt` | Runtime dependency: `requests` (pinned) |
| `requirements-dev.txt` | Test dependencies: `requests`, `pytest` |
| `.keepalive` | A timestamp written monthly by `keepalive.yml`. Don't edit it. |

**Environment variables** read by the scripts:

| Variable | Used by | Meaning |
|---|---|---|
| `SLACK_BOT_TOKEN` | both scripts | The bot token (`xoxb-…`). It comes from the repo secret of the same name. |
| `FORCE_POST` | both scripts | `"true"` skips the due and duplicate checks. The workflows set it from the `force` dispatch input, and it's false by default. |
| `CRONJOB_API_KEY`, `GITHUB_PAT` | `setup_cron_jobs.py` only | The cron-job.org API key, and the fine-grained PAT that the jobs call GitHub with |

## Why it's built this way (the reliability design)

**Incident, 2026-08-31.** The Monday on-call post silently didn't go out.
GitHub documents its `schedule` trigger as *best effort*: it can be
delayed or dropped under load, and GitHub doesn't retry or backfill. That
day, all four scheduled attempts were dropped. The one very late run that
did fire still skipped, because the gate at the time required landing in one
*exact* hour. The message never went out, and nothing reported the failure.

The design was rebuilt around one rule: **a run that fires late, or a day
that gets dropped entirely, must still deliver the message, just later,
instead of silently giving up.**

**The gate.** Both scripts ask "has the target moment passed, and haven't I
sent this yet?" (`slack_utils.due_and_unannounced`) instead of "is it
exactly the target hour?". Once the message is due, that stays true until
it's sent. The check reads Slack's own message history, not a flag the bot
keeps, so any run, whenever it executes, catches up.

- `post_oncall.py` can catch up for the whole week.
- `oncall_reminder.py` checks two weeks on every run. The first is this
  week's reminder, whose Friday is always in the past once you're inside the
  week, even on the Monday itself. The second is next week's, once its
  Friday has arrived. So a reminder isn't lost at the Friday → Monday
  boundary, which a naive "always look at the *next* Monday" would do.

**The schedule.** An external cron service fires the real trigger on time
(see [Scheduling](#scheduling-and-the-external-cron-trigger)). GitHub's own
`schedule` stays as a twice-daily backup so the bot still recovers if that
service is down. Backup runs are cheap: about 120 runs a month across both
workflows, roughly 6% of the private-repo free Actions quota. Each run bills
a minimum of one full minute even though it takes about 10–15 seconds, so
the cost depends on how many runs there are. An earlier hourly design
would have used about 73% of the account's quota on this bot alone.

**Dedup.** `already_announced()` scans Slack history from the gate's own
target moment onwards (not a fixed "last N messages" page) for the
`_Week N-YYYY_` marker in every message, and pages through everything since
then. A fixed-size page stops working once the due window can stay open for
a week: in a busy channel the marker could scroll out of view, and every
later run would post a duplicate.

**Dedup failures are loud, not silent.** If Slack's history API returns an
error, `already_announced()` *raises* rather than assuming "not posted yet"
and posting. On **2026-09-01** the channel was passed by `#name`, but
`conversations.history` needs an ID. Every check failed with
`channel_not_found`, and the old fail-open behaviour reposted on every run
for a day. Now the run fails, GitHub emails the repo admins, and the next run
tries again. A transient error costs a few hours' delay instead of a flood of
posts or a silent miss. Anything that calls it must pass a real channel ID.
`post_oncall.py` resolves `#tech-support` once with `resolve_channel_id()`
before any checks. On a `missing_scope` error, the message includes Slack's
`needed` and `provided` scopes and reminds you to reinstall the app.

**Concurrency.** Both workflows declare a `concurrency` group scoped by
`${{ github.ref }}`. Two runs that land close together queue instead of
racing each other into a duplicate post, and a manual test run on a feature
branch can't hold up the real run on `main`.

**Only `force: true` skips the checks.** `workflow_dispatch` is now a
*routine* trigger, because the external cron uses it, so dispatched runs go
through the same due and duplicate checks as everything else. The
workflows' `force` boolean input reaches the scripts as `FORCE_POST` and
skips both checks. It's the escape hatch for humans, and ticking it **will**
send a duplicate if this week's message has already gone out.

## Scheduling and the external cron trigger

GitHub's `schedule` trigger is best effort. The 2026-08-31 incident was
GitHub simply not running the workflow. `workflow_dispatch` runs almost
immediately. So the external cron service calls the dispatch API as the
on-time trigger, and GitHub's `schedule` is kept as a cheap backup:
`cron: '0 5,11 * * *'`. That's 08:00 and 14:00 Beirut in summer, and
07:00 and 13:00 in winter, because GitHub cron runs on UTC only. Both runs
are in working hours on purpose, so a message that needs catching up goes
out during the day rather than in the evening.

### Setting up cron-job.org

[cron-job.org](https://cron-job.org) is free and needs no payment details.
Any similar service works the same way, whether that's EasyCron, Zapier
Schedule, or an always-on machine running `curl`.

**1. Create a GitHub token.** Make a fine-grained personal access token
scoped to this repository only, with **Actions: Read and write**. That's the
only permission it needs. It can't read the code or push commits.

**2. Create the two cron jobs.** The easiest way is the helper script, which
creates both through cron-job.org's API. The API key is under cron-job.org →
Settings → API.

```bash
export CRONJOB_API_KEY=...    # cron-job.org API key
export GITHUB_PAT=...         # the token from step 1

python3 scripts/setup_cron_jobs.py --dry-run   # inspect the payloads first
python3 scripts/setup_cron_jobs.py             # create them
```

The script is safe to re-run. It skips jobs whose title already exists, so
you can't end up with duplicate triggers. If you'd rather set them up by
hand in the cron-job.org UI, create one per workflow:

| Job | Schedule (set the job's timezone to `Asia/Beirut`) | URL |
|---|---|---|
| Weekly on-call post | Mondays, 07:00 | `https://api.github.com/repos/devwithmuscle/techsupport-oncall-bot/actions/workflows/oncall.yml/dispatches` |
| Friday reminder DM | Fridays, 08:00 | `https://api.github.com/repos/devwithmuscle/techsupport-oncall-bot/actions/workflows/oncall-reminder.yml/dispatches` |

For each job, set:

- **Method**: `POST`
- **Headers**:
  - `Authorization: Bearer <your token>`
  - `Accept: application/vnd.github+json`
  - `X-GitHub-Api-Version: 2022-11-28`
  - `User-Agent: cron-job.org`
- **Body**:
  ```json
  {"ref": "main"}
  ```

The body deliberately sends **no `inputs`**, so `force` stays at its default
of `false` and the run respects the duplicate check. Never add
`"inputs": {"force": true}` to a recurring job. It would repost on every
trigger.

A successful dispatch returns **HTTP 204 No Content** with an empty body.
Set the job to treat any non-2xx response as a failure and email you.

**3. Verify** by looking in the Actions tab for a run with event
`workflow_dispatch` at the scheduled minute.

### Testing it by hand

```bash
curl -X POST \
  -H "Authorization: Bearer <token>" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  https://api.github.com/repos/devwithmuscle/techsupport-oncall-bot/actions/workflows/oncall.yml/dispatches \
  -d '{"ref":"main"}'
```

This runs the workflow straight away. It still does nothing if the message
already went out this week, which is what should happen.

### If the token expires

Fine-grained PATs expire. When one does, the cron job starts getting 401 and
the on-time trigger silently stops. GitHub's twice-daily backup `schedule`
still delivers the message, just late. To rotate the token:

1. Create a new token with the same settings (this repo only, Actions: Read
   and write).
2. In cron-job.org, replace the `Authorization` header on **both** jobs.
3. Trigger one of them by hand from cron-job.org and check for a 204.

Put a calendar reminder in for the token's expiry date, and keep cron-job.org's
failure emails turned on.

## Setup from scratch

You only need this to run the bot against a new workspace or channel. The
live setup is already done.

1. **Create or configure a Slack app** with a bot token (`xoxb-…`) that has
   these OAuth scopes:

   | Scope | Needed for |
   |---|---|
   | `chat:write` | Posting the announcement and the reminder |
   | `im:write` | Opening a DM with the on-call person (`conversations.open`) |
   | `im:history` | The duplicate check on the reminder DM |
   | `channels:history` / `groups:history` | The duplicate check on the channel post (public / private channel) |
   | `channels:read` / `groups:read` | Resolving `#tech-support` to a channel ID |
   | `channels:manage` / `groups:write.topic` | Updating the channel topic |

   Invite the bot to `#tech-support`. **After adding a scope, reinstall the
   app** and update the secret. A token only carries the scopes it had when
   the app was installed.

2. **Add the token as a GitHub Actions secret** named `SLACK_BOT_TOKEN`
   (Settings → Secrets and variables → Actions).

3. **Edit `oncall_config.py`**: set `TEAM`, `ROTATION_START` and `LOCAL_TZ`.

4. **Change `CHANNEL` in `post_oncall.py`** if you're not using
   `#tech-support`.

5. **Set up the cron-job.org trigger** as described in
   [Scheduling](#setting-up-cron-joborg).

6. **Make sure Actions has write access** for `keepalive.yml`
   (Settings → Actions → General → Workflow permissions), so its monthly
   commit can be pushed.

The workflows pick up the schedule as soon as they're on the default branch.

## Running locally and testing

```bash
pip install -r requirements-dev.txt
pytest -q
```

There are 55 tests at the time of writing, and none of them need a Slack
token or network access. Slack responses and the clock are mocked.

| File | Covers |
|---|---|
| `test_oncall_config.py` | Week boundaries, round-robin order, overrides (including unknown IDs), and **the live schedule and team order**, so an accidental reorder fails CI |
| `test_post_oncall.py` | Message and topic formatting, plus end-to-end `main()` runs against a simulated clock: on time, not yet due, late by hours, whole day missed, already posted, dispatch with and without `force`, and passing a channel ID (not `#name`) to the history check |
| `test_oncall_reminder.py` | Next-Monday maths, message format, and end-to-end `main()` runs: on time, before Friday, late on Saturday, whole weekend missed (catches up on Monday), already sent |
| `test_slack_utils.py` | `is_due`, `week_marker`, `already_announced` (including pagination, the `oldest` parameter and raising on errors), and every Slack wrapper's success and error paths |

To run a script for real against Slack, you need the token:

```bash
SLACK_BOT_TOKEN=xoxb-... python3 post_oncall.py
SLACK_BOT_TOKEN=xoxb-... FORCE_POST=true python3 post_oncall.py   # skip the checks
```

Without `FORCE_POST=true` this behaves exactly like a scheduled run. It goes
through the due gate and the duplicate check, so it may print
`Not due, or already posted...` and exit without posting. **This posts to
the real channel**, so use a test workspace or channel if you're
experimenting.

## Manually triggering a run

In the GitHub UI: **Actions** → pick the workflow → **Run workflow**. The
`force` checkbox is unticked by default. Leave it that way unless you really
want to send again.

From the CLI:

```bash
# Normal run: goes through the due check and duplicate check, so it
# does nothing if this week's message already went out. Safe any time.
gh workflow run oncall.yml
gh workflow run oncall-reminder.yml

# Forced run: skips both checks and posts immediately. WILL create a
# duplicate if the message already went out this week.
gh workflow run oncall.yml -f force=true

# Watch the most recent run
gh run watch "$(gh run list --workflow oncall.yml --limit 1 --json databaseId -q '.[0].databaseId')"
```

## Message format

Monday channel post (`post_oncall.py`), shown for the week of 2026-10-05:

```
:calendar: *Tech Support On-Call Schedule*
Monday, Oct 05 - Sunday, Oct 11

This week: <@U09G7RFKQDN>
Next week: Ahmad Abdel Sater

_Week 41-2026_
```

The channel topic becomes `On-call: Hussein Yassine`.

Friday DM reminder (`oncall_reminder.py`), sent to Hussein on Friday
2026-10-02:

```
:calendar: *Tech Support On-Call Schedule*
Monday, Oct 05 - Sunday, Oct 11

You're on call starting Monday.

_Week 41-2026_
```

The channel post never uses `@channel` or `@here`. A broad ping every week
teaches people to mute the channel, and tagging the on-call person directly
is enough. The trailing `_Week N-YYYY_` line is the dedup marker that
`already_announced()` looks for on every run. It's plain visible text,
just de-emphasised, so anyone reading the channel history can see why a
duplicate was or wasn't sent. The marker uses the ISO week and ISO year of
the rotation Monday.

## Troubleshooting

**The message didn't arrive.** Check the workflow's run log in the Actions
tab. Both scripts print exactly why they didn't post:

- `Not due, or already posted for this rotation week (<target> <tz>), skipping.`
  Either it isn't time yet, or it already went out. Look for the week's
  marker in the channel or DM history to tell which.
- `Nothing due, skipping.` (reminder only): neither candidate week's Friday
  target has arrived yet.
- A Python traceback or `Slack API error: ...`: a real Slack API failure,
  such as a bad token, a missing scope or a channel not found. It fails the
  run, and GitHub emails repo admins about failed runs by default.

If none of that explains it, check whether the workflow ran at all. If
neither workflow has run in the last several hours, check cron-job.org's job
history (a 401 means the PAT expired) and GitHub's status page.

**The wrong person was announced.** Run the
[preview one-liner](#previewing-the-schedule-before-you-merge) on `main`. If
the preview is right but the post was wrong, the config probably changed
after that week's post went out. See
[changing the rotation mid-week](#changing-the-rotation-mid-week). If the
preview is wrong too, check `OVERRIDES` for a date that isn't a Monday and
check that `ROTATION_START` is the Monday you meant.

**`missing_scope` error.** The error shows the `needed` and `provided`
scopes. If `needed` is already ticked in the Slack app config, the token is
older than the scope: reinstall the app and update `SLACK_BOT_TOKEN`.

**`channel_not_found` or `not_in_channel`.** The bot isn't in the channel,
or `CHANNEL` in `post_oncall.py` doesn't match the channel's name. Invite
the bot with `/invite @<bot name>`.

**`Override references unknown slack_user_id`.** An `OVERRIDES` entry points
at someone who isn't in `TEAM`. Fix the ID or remove the entry.

**A duplicate was posted.** Either someone ran the workflow with
`force: true`, which skips the duplicate check by design, or a recurring
external cron job was set up to send `"inputs": {"force": true}`. In that
case, check its request body and remove `inputs` entirely. A forced run's log
shows `force=true - posting immediately, skipping the due and duplicate
checks.`

**Scheduled runs stopped completely, with no runs in the Actions history
for 2+ months.** GitHub turns off `schedule` triggers on a repo after 60 days
with no activity. `keepalive.yml` exists to prevent that with a monthly
commit. If it has stopped running too (for example it was disabled by hand,
or its `permissions: contents: write` was removed), re-enable it from the
Actions tab.

## Known limitations

- **The jobs still run on GitHub Actions.** The external cron makes the
  *trigger* punctual and independent, but the job itself runs on GitHub's
  infrastructure. A GitHub Actions outage still delays delivery, and the
  catch-up design then sends the message late rather than never. Removing
  that dependency means running the scripts somewhere else entirely, such as
  Cloud Run, Lambda or a Worker, which is a bigger change than this bot has
  needed so far.
- **The external trigger can fail on its own**: an expired PAT, a deleted
  cron job, or cron-job.org itself being down. GitHub's twice-daily backup
  `schedule` covers all three, so the message arrives late, not never. Keep
  failure emails on for the cron jobs so you find out.
- **Actions minutes.** The backup schedule is deliberately infrequent to
  stay well inside the private-repo free quota (see above). If this repo's
  Actions usage grows for other reasons, redo that sum.
- **No alerting beyond GitHub's failed-run email.** A bad token or revoked
  scope now fails the run loudly instead of silently posting duplicates, but
  nothing pages anyone.
- **Overrides don't cascade.** An override changes exactly one week. For a
  swap, you have to add both halves yourself.
- **Mid-week changes don't re-post by themselves.** See
  [changing the rotation mid-week](#changing-the-rotation-mid-week).

## Contributing

1. Branch off `main`. Don't push to it directly.
2. Make the change. If it affects who is on call, update the schedule tests
   in `test_oncall_config.py` so CI pins the intended weeks.
3. Run `pytest -q` locally, then open a PR. `tests.yml` runs the same suite.
4. Merge. The next run picks the change up from `main`, with no deploy step.
5. If the change affects the current week, follow
   [changing the rotation mid-week](#changing-the-rotation-mid-week).

Code style: plain standard-library Python plus `requests`, with no framework.
Comments explain *why*. Most of the non-obvious choices trace back to one of
the incidents above, so read the comment before "simplifying" something.

## History

| Date | Change |
|---|---|
| 2026-08-03 | Rotation starts: Ralph → Ahmad → Hussein |
| 2026-08-31 | **Incident**: GitHub dropped every scheduled run and the Monday post never went out. Catch-up gate, history-based dedup and concurrency groups added. |
| 2026-09-01 | **Incident**: `#name` passed to `conversations.history` meant every dedup check failed, and fail-open reposted all day. Channel ID now resolved first, and dedup fails closed. |
| 2026-09-01 | External cron-job.org trigger becomes the primary trigger. GitHub `schedule` cut to a twice-daily backup. |
| 2026-09-01 | Order tidied to Hussein → Ralph → Ahmad, with the anchor moved to 2026-07-27 so no weeks changed |
| 2026-09-28 | Ralph is travelling the week of 2026-10-05, so the order becomes **Ralph → Hussein → Ahmad from 2026-09-28**: Ralph 09-28, Hussein 10-05, Ahmad 10-12, and repeating |
| 2026-09-28 | Backup `schedule` moved from 08:00/20:00 to 08:00/14:00 Beirut so catch-up messages don't arrive in the evening |
