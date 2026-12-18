# techsupport-oncall-bot

A Slack bot that runs the tech support on-call rotation for a 3-person team.
It's built on GitHub Actions and a small Cloudflare Worker, with no server to
manage:

- **Monday 07:00 (Asia/Beirut)**: posts the week's on-call schedule to
  `#tech-support` and sets the channel topic to `On-call: <name>`.
- **Friday 08:00 (Asia/Beirut)**: DMs the person going on call *next* week a
  heads-up.

Who is on call lives in a small Cloudflare Worker ([`worker/`](worker/)),
and you change it from Slack, including from your phone, with the `/oncall`
slash command: cover, swaps, reorders, adding or removing people, a change
history and undo. A change takes effect immediately, with no commit, PR or
deploy, and it's announced in `#tech-support`. See
[Changing the schedule from Slack](#changing-the-schedule-from-slack-oncall).

The weekly post and the Friday reminder are two small Python scripts that
GitHub Actions runs on a schedule. They ask the Worker who is on call and
talk directly to the Slack Web API. "Did I already post this?" is answered
by reading Slack's own message history.

## Table of contents

- [Current rotation](#current-rotation)
- [Quick reference: common tasks](#quick-reference-common-tasks)
- [How it works](#how-it-works)
  - [Architecture](#architecture)
  - [A week in the life of the bot](#a-week-in-the-life-of-the-bot)
  - [How the on-call person is calculated](#how-the-on-call-person-is-calculated)
- [Changing the schedule from Slack (`/oncall`)](#changing-the-schedule-from-slack-oncall)
  - [Commands](#commands)
  - [What a change does](#what-a-change-does)
  - [Who can change it](#who-can-change-it)
  - [Setting up the Worker (one time)](#setting-up-the-worker-one-time)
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

Type `/oncall` in Slack for the live schedule (next 8 weeks, manual changes
marked), `/oncall team` for the order and `/oncall history` for recent
changes.

When the Worker took over, the order was **Ralph → Hussein → Ahmad**,
repeating weekly, anchored so that Ralph had the week of **Monday
2026-09-28**. That seed is `SEED` in
[`worker/src/rotation.ts`](worker/src/rotation.ts). It's only read while KV
is empty. After the first `/oncall` change, KV is the source of truth.

## Quick reference: common tasks

| I want to… | Do this |
|---|---|
| See who's on call | `/oncall` in Slack (`/oncall 12` for more weeks) |
| Put someone on a week (PTO, travel, cover) | `/oncall set next ahmad` |
| Swap two weeks | `/oncall swap next +2` |
| Undo a manual change for one week | `/oncall clear next` |
| Change the order for good | `/oncall team order ralph ahmad hussein` (starts next week) |
| Add or remove someone | `/oncall team add @nour` / `/oncall team remove ralph` |
| See who changed what | `/oncall history` |
| Revert the last change | `/oncall undo` |
| Check why a message didn't go out | Read the workflow's run log in the Actions tab. See [troubleshooting](#troubleshooting) |
| Run the tests | `pip install -r requirements-dev.txt && pytest -q`, and `cd worker && npm ci && npm test` |
| Rotate the GitHub token used by cron-job.org | See [If the token expires](#if-the-token-expires) |

## How it works

### Architecture

```mermaid
flowchart LR
    subgraph Triggers
        CJ["cron-job.org<br/>(primary, punctual)"]
        GS["GitHub schedule<br/>(backup, 05:00 + 11:00 UTC)"]
        CF["Worker cron<br/>(second on-time trigger)"]
    end
    subgraph GHA["GitHub Actions"]
        W1["oncall.yml"] --> P1["post_oncall.py"]
        W2["oncall-reminder.yml"] --> P2["oncall_reminder.py"]
        P1 --> CFG["oncall_config.py<br/>(asks the Worker)"]
        P2 --> CFG
        P1 --> SU["slack_utils.py<br/>(due gate, dedup, Slack API)"]
        P2 --> SU
    end
    CJ -- "workflow_dispatch<br/>Mon 07:00 / Fri 08:00" --> W1
    CJ --> W2
    GS --> W1
    GS --> W2
    CF -- "workflow_dispatch<br/>Mon 07:00 / Fri 08:00" --> W1
    CF --> W2
    SU -- "chat.postMessage<br/>conversations.setTopic" --> CH["#tech-support"]
    SU -- "conversations.open<br/>chat.postMessage" --> DM["DM to next<br/>on-call person"]
    SU -- "conversations.history<br/>(duplicate check)" --> CH
    SU -- "conversations.history" --> DM
    CFG -- "GET /api/schedule" --> WK["On-call Worker<br/>(Cloudflare + KV)"]
    SL["/oncall in Slack"] -- "slash command" --> WK
    WK -- "change announcement,<br/>topic, DMs" --> CH
    WK -- "watchdog: sends a missed<br/>post or reminder itself" --> CH
    WK -.-> DM
```

The repo has four workflows:

| Workflow | Script | Triggers | Does |
|---|---|---|---|
| [`oncall.yml`](.github/workflows/oncall.yml) ("Post weekly on-call") | `post_oncall.py` | cron-job.org and Worker dispatch (Mon 07:00), backup `schedule`, manual | Posts the schedule to `#tech-support` and sets the channel topic |
| [`oncall-reminder.yml`](.github/workflows/oncall-reminder.yml) ("DM upcoming on-call reminder") | `oncall_reminder.py` | cron-job.org and Worker dispatch (Fri 08:00), backup `schedule`, manual | DMs next week's on-call person |
| [`tests.yml`](.github/workflows/tests.yml) ("Tests") | `pytest -q` | every push and PR | Runs the test suite on Python 3.12 |
| [`tests.yml`](.github/workflows/tests.yml), `worker` job | `npm test` in `worker/` | every push and PR | Typechecks and tests the Worker |
| [`keepalive.yml`](.github/workflows/keepalive.yml) ("Keepalive") | n/a | 03:00 UTC on the 1st of each month, manual | Commits a timestamp to `.keepalive` so GitHub doesn't disable the schedules after 60 days of inactivity |

Each Slack-facing workflow has **three independent triggers and a watchdog**:

1. **An external cron service (cron-job.org)**, the original on-time
   trigger. It calls GitHub's `workflow_dispatch` API at the exact target
   time, and a dispatch runs almost immediately. GitHub's own `schedule`
   doesn't.
2. **The on-call Worker's Cloudflare cron**, a second on-time trigger that
   makes the same dispatch call at the same moment. Cloudflare's crons
   don't depend on cron-job.org or its token.
3. **GitHub's `schedule`, a twice-daily backup**, for when both of the
   above miss.
4. **The Worker's watchdog.** At :30 past each hour, starting two hours
   after each target and running until 20:30, it checks Slack for that
   week's message. If it
   still hasn't gone out, the Worker sends it itself, with the same text and
   marker, and DMs the admins. That covers a GitHub Actions outage as well.
   See [The Worker's backup trigger and watchdog](#the-workers-backup-trigger-and-watchdog).

Every path uses the same `Week N-YYYY` marker and checks Slack history
first, so an extra trigger from any of them does nothing. Only a manual run
with `force: true` skips those checks.

### A week in the life of the bot

Using the current rotation as the example:

| When (Asia/Beirut) | What happens |
|---|---|
| **Fri 2026-10-02 08:00** | cron-job.org dispatches `oncall-reminder.yml`, and so does the Worker's cron (if `GITHUB_DISPATCH_TOKEN` is set). Whichever run comes second finds the marker and exits. The script works out that week 41 (Mon 10-05) belongs to Hussein, opens a DM with him, finds no `Week 41-2026` marker in that DM since Friday 08:00, and sends *"You're on call starting Monday."* |
| Fri 10:30–20:30, at :30 past each hour | The Worker's watchdog finds `Week 41-2026` in Hussein's DM and does nothing. Had nothing gone out, it would send the reminder itself and DM the admins. |
| Fri–Sun, twice a day | The backup `schedule` runs both workflows. Each one sees its marker already in Slack history, or sees it isn't due yet, logs why and exits without posting. |
| **Mon 2026-10-05 07:00** | cron-job.org dispatches `oncall.yml`. The script works out Hussein is on call this week and Ahmad next, posts the schedule to `#tech-support` tagging `@Hussein`, and sets the topic to `On-call: Hussein Yassine`. |
| Mon 09:30–20:30, at :30 past each hour | The Worker's watchdog finds `Week 41-2026` in `#tech-support` and does nothing. |
| Mon–Sun, twice a day | Backup runs of `oncall.yml` find `Week 41-2026` in the channel since Monday 07:00 and exit. |

If a trigger is missed, whether the run is late, dropped, or the whole day
is skipped, the next run that does execute notices the message is **due and
not yet sent**, and sends it then. The message goes out late instead of not
at all.

### How the on-call person is calculated

The Worker keeps one JSON document in Workers KV: the team in rotation
order, a `rotation_start` Monday, per-week overrides and the change history.
For any week:

1. If that week's Monday has an override (from `set` or `swap`), it wins.
2. Otherwise it's `team[weeks_since_rotation_start % len(team)]`, a plain
   round-robin.

`oncall_config.py` asks the Worker's `/api/schedule` for this week and next,
and nothing more. The Python side has no rotation logic of its own, so
there's only one place where the answer can come from.

Things worth knowing:

- **Overrides are one week only.** `set` changes exactly one week and
  doesn't push anyone's later turns along. `swap` writes both halves for you.
- **`team` changes keep the current week.** `team order`, `add` and
  `remove` re-anchor the rotation on the `from` week (next week by default).
  Any week before that keeps whoever had it, pinned as an override if
  necessary, so a reorder can never silently change who is on call right
  now.
- **"Today" is worked out in Asia/Beirut**, on both the Python and Worker
  side, not on a UTC clock, so the Monday and Friday boundaries are local
  ones.

## Changing the schedule from Slack (`/oncall`)

### Commands

Anyone in the workspace can view:

| Command | Shows |
|---|---|
| `/oncall` | The next 8 weeks. Weeks changed by hand are marked *(changed)*. `/oncall 12` shows more (up to 26). |
| `/oncall team` | The rotation order and each person's next rotation week |
| `/oncall history` | The last 10 changes: when, who, the command, and which weeks moved. `/oncall history 25` shows more (up to 100). |
| `/oncall help` | All of this |

Only the schedule admins (see [Who can change it](#who-can-change-it)) can change it:

| Command | Does |
|---|---|
| `/oncall set <week> <person>` | Puts someone on one week. They can be anyone in Slack, not only the team. |
| `/oncall swap <week> <week>` | Swaps who is on two weeks |
| `/oncall clear <week>` | Removes a manual change, so the week goes back to the normal rotation |
| `/oncall team order <person> <person> … [from <week>]` | Sets the whole order. The first person takes `<week>` (next week by default), and it cycles from there. |
| `/oncall team add <person> [from <week>]` | Adds someone to the rotation. They go last in the cycle, and the current cycle carries on. |
| `/oncall team remove <person> [from <week>]` | Takes someone out. If it was their turn that week, the next person in the order takes it. |
| `/oncall undo` | Reverts the last change. The undo is recorded too, so undoing it again redoes the change. |

- **`<week>`** is `this`, `next`, `+3` (3 weeks from now), `22-dec`, `dec-22`
  or `2026-12-22`. Any day in the week works. Without a year, it's the next
  time that date comes round. Changes must be for this week or later, and
  within the next 52 weeks.
- **`<person>`** is a team member's name (first name, last name or the
  start of the full name, e.g. `ahmad`) or an `@mention`. Use an `@mention`
  for someone who isn't on the team yet.

Replies are only visible to you. Every reply to a change lists the weeks
that moved, and `/oncall undo` is there if it wasn't what you meant.

### What a change does

A change is saved as soon as you send the command, and then:

1. **`#tech-support` gets an announcement**: who changed it, what changed,
   and each week that moved (`Ralph Rizk → Ahmad Abdel Sater`). If this
   week's person changed, it ends with `On call now: @them`.
2. **If this week changed**, the channel topic is updated to
   `On-call: <name>`.
3. **If this week or next week changed**, the person taking it over gets a
   DM, and so does the person coming off it. The DM to the incoming person
   carries the week's `Week N-YYYY` marker, so it counts as their Friday
   reminder and they don't get a second one.
4. The next Monday post and Friday reminder use the new schedule
   automatically.

The announcement deliberately has **no** `Week N-YYYY` marker in it. The
Monday post looks for that marker in `#tech-support` to tell whether it
already went out, so a marker in a change announcement could suppress it.

If an announcement, topic update or DM fails (for example, the bot was
removed from the channel), the change is still saved, and you get a second
private reply listing what failed.

### Who can change it

Only the Slack user IDs in `ADMIN_USER_IDS` in
[`worker/wrangler.toml`](worker/wrangler.toml) can make changes. Right now
that's Hussein Yassine (`U09G7RFKQDN`). Anyone else who tries is told who to
ask. Adding an admin is a one-line change to that file plus
`npx wrangler deploy`. It's kept out of `/oncall` on purpose, so nobody can
make themselves an admin from Slack.

Every request is checked against Slack's signing secret, and anything older
than 5 minutes is rejected, so only your Slack app can call the command.
`/api/schedule` (what GitHub Actions reads) needs the `ONCALL_API_TOKEN`
bearer token.

### Setting up the Worker (one time)

Do this **before** merging the change that moved the schedule to the Worker.
From then on, the Monday and Friday runs read the Worker, and they fail
loudly if it isn't there.

1. **Install and log in.**

   ```bash
   cd worker
   npm ci
   npx wrangler login
   ```

   If npm blocks `workerd`'s install script, run
   `npm install-scripts approve workerd`. You only need it for `wrangler dev`.

2. **Create the KV namespace** and paste the `id` it prints into
   `wrangler.toml` (replacing `REPLACE_WITH_KV_NAMESPACE_ID`):

   ```bash
   npx wrangler kv namespace create ONCALL
   ```

3. **Add the secrets.** Each command prompts for the value:

   ```bash
   npx wrangler secret put SLACK_SIGNING_SECRET   # Slack app → Basic Information → Signing Secret
   npx wrangler secret put SLACK_BOT_TOKEN        # the same xoxb- token as the GitHub secret
   openssl rand -hex 32                            # make an API token, then:
   npx wrangler secret put ONCALL_API_TOKEN
   ```

4. **Deploy**, and note the URL it prints
   (`https://techsupport-oncall.<subdomain>.workers.dev`):

   ```bash
   npx wrangler deploy
   curl -s -H "Authorization: Bearer <ONCALL_API_TOKEN>" https://techsupport-oncall.<subdomain>.workers.dev/api/schedule
   ```

   The `curl` should show this week and next.

5. **Add the slash command to the Slack app** (api.slack.com/apps → the app):
   - **Slash Commands → Create New Command**: command `/oncall`, request URL
     `https://techsupport-oncall.<subdomain>.workers.dev/slack/command`,
     usage hint `[set|swap|clear|team|history|undo|help]`, and tick
     **Escape channels, users, and links sent to your app**, so
     `@mentions` arrive as user IDs.
   - **OAuth & Permissions**: add the `users:read` bot scope, which is used
     to get the name of someone `@mentioned` who isn't on the team.
     Creating the command adds `commands` on its own.
   - **Reinstall the app** when Slack asks. If the bot token changes, update
     it in both places: the `SLACK_BOT_TOKEN` GitHub secret and
     `npx wrangler secret put SLACK_BOT_TOKEN`.

6. *(Optional, recommended)* **Let the Worker trigger the workflows**:
   create a fine-grained PAT (github.com → Settings → Developer settings →
   Fine-grained tokens) for this repository only, with **Actions: Read and
   write**, then run `npx wrangler secret put GITHUB_DISPATCH_TOKEN`.
   Without it, the Worker's watchdog still sends any missed message.

7. **Give GitHub Actions the Worker** (Settings → Secrets and variables →
   Actions):
   - *Secret* `ONCALL_API_TOKEN`: the same value as in step 3.
   - *Variable* `ONCALL_API_URL`: the workers.dev URL from step 4.

8. **Try it**: `/oncall` in Slack, then merge.

To change the Worker's code later, edit `worker/`, run `npm test`, and run
`npx wrangler deploy`. Schedule changes never need a deploy.

## Changing the post times, channel or timezone

Each of these is set in more than one place, so change all of them together:

| Change | Edit |
|---|---|
| Monday post time | `TARGET_LOCAL_HOUR` in `post_oncall.py`, **and** the cron-job.org job's schedule (plus `JOBS` in `scripts/setup_cron_jobs.py`), **and** `JOBS` in `worker/src/scheduled.ts` |
| Friday reminder time | `TARGET_LOCAL_HOUR` in `oncall_reminder.py`, **and** the cron-job.org job (plus `JOBS` in the setup script), **and** `JOBS` in `worker/src/scheduled.ts` |
| Reminder day (e.g. Thursday) | `target_friday = candidate_monday - timedelta(days=3)` in `oncall_reminder.py`, the cron job, the `wday` in the setup script, and `JOBS`, the cron days and `ensureReminder` in `worker/` |
| Channel | `CHANNEL` in `post_oncall.py` **and** `CHANNEL` in `worker/wrangler.toml` (where changes are announced). Invite the bot to the new channel. |
| Timezone | `LOCAL_TZ` in `oncall_config.py`, `LOCAL_TZ` in `worker/wrangler.toml`, the cron-job.org job timezone, and `TIMEZONE` in the setup script |

If the script's target time is **later** than the cron job, the dispatch
arrives before the message is due and does nothing, so the message only
goes out on the next backup run, up to 18 hours late. If the script's target
is **earlier**, the message still goes out on time, when the cron job fires.
Keep the two the same.

## Code reference

| File | Contents |
|---|---|
| [`oncall_config.py`](oncall_config.py) | `LOCAL_TZ`, `get_week_start`, `get_week_range`, and `get_person_for_week` / `get_current_and_next`, which ask the Worker's `/api/schedule`. **Raises** if the Worker can't be reached or a week has nobody on it. |
| [`post_oncall.py`](post_oncall.py) | `build_message(today)`, `build_topic(today)`, `main()`. Resolves `#tech-support` to an ID, runs the due and duplicate check against Monday 07:00, posts, then updates the topic. A topic failure only prints a warning and never fails the run. |
| [`oncall_reminder.py`](oncall_reminder.py) | `get_next_monday`, `build_message`, `send_reminder_for`, `main()`. Checks two candidate weeks per run, this week's Monday and then next week's, each against its own Friday 08:00, and sends the oldest one that's due. |
| [`slack_utils.py`](slack_utils.py) | Shared Slack and gate helpers:<br/>• `local_now(tz)`: the current time in the local zone<br/>• `is_due(tz, target)`: true once the target moment has passed, and stays true<br/>• `week_marker(monday)`: `"Week N-YYYY"` (ISO week and ISO year)<br/>• `already_announced(token, channel_id, marker, since)`: pages through `conversations.history` since `since`. **Raises** on any API error. It never assumes "not posted".<br/>• `due_and_unannounced(...)`: the combined gate both scripts use<br/>• `resolve_channel_id`, `open_dm`, `post_message`, `set_channel_topic`: thin Slack Web API wrappers that raise on `ok: false` |
| [`worker/src/rotation.ts`](worker/src/rotation.ts) | The schedule model: `SEED`, overrides, the round-robin, diffs between two schedules, and re-anchoring for `team` changes that keeps the current week |
| [`worker/src/commands.ts`](worker/src/commands.ts) | `/oncall` parsing (weeks, people) and every command. Returns the reply plus the new state and history entry when something changed. |
| [`worker/src/effects.ts`](worker/src/effects.ts) | What a change sends: the `#tech-support` announcement, the topic and the DMs |
| [`worker/src/slack.ts`](worker/src/slack.ts) | Slack signature verification and the Web API calls |
| [`worker/src/scheduled.ts`](worker/src/scheduled.ts) | The Cloudflare cron: dispatches the workflows at the target hour, and the watchdog that sends a missing Monday post or Friday reminder itself (same text and marker as the Python scripts) and alerts the admins |
| [`worker/src/store.ts`](worker/src/store.ts) | Loads and saves the schedule in KV |
| [`worker/src/index.ts`](worker/src/index.ts) | Routes `/slack/command`, `/api/schedule` and `/health`, and loads and saves KV |
| [`worker/wrangler.toml`](worker/wrangler.toml) | Worker config: KV binding, `ADMIN_USER_IDS`, `CHANNEL`, `LOCAL_TZ`, `GITHUB_REPO`, and the cron (hourly on Mondays and Fridays) |
| [`scripts/setup_cron_jobs.py`](scripts/setup_cron_jobs.py) | Creates both cron-job.org jobs through their API. Supports `--dry-run` and prints payloads with the token redacted. It's idempotent: jobs with an existing title are skipped. It retries cron-job.org's 429 rate limit. |
| `test_*.py`, `conftest.py` | pytest suite, one file per module. `conftest.py` swaps the Worker call for a fixed rotation. See [testing](#running-locally-and-testing). |
| `worker/test/*.test.ts` | vitest suite for the Worker |
| `requirements.txt` | Runtime dependency: `requests` (pinned) |
| `requirements-dev.txt` | Test dependencies: `requests`, `pytest` |
| `.keepalive` | A timestamp written monthly by `keepalive.yml`. Don't edit it. |

**Environment variables** read by the scripts:

| Variable | Used by | Meaning |
|---|---|---|
| `SLACK_BOT_TOKEN` | both scripts | The bot token (`xoxb-…`). It comes from the repo secret of the same name. |
| `ONCALL_API_URL` | both scripts | The Worker's base URL. It comes from the repo variable of the same name. |
| `ONCALL_API_TOKEN` | both scripts | Bearer token for the Worker's `/api/schedule`. It comes from the repo secret of the same name. |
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

### The Worker's backup trigger and watchdog

[`worker/src/scheduled.ts`](worker/src/scheduled.ts) runs on a Cloudflare
cron at :00 and :30 past every hour on Mondays and Fridays. Each run works out the Beirut time,
so the job is daylight-saving safe without editing the cron.

| Beirut time | What the Worker does |
|---|---|
| Mon 07:00 / Fri 08:00 | Dispatches `oncall.yml` / `oncall-reminder.yml` on `main` with no inputs, just as cron-job.org does |
| Mon 09:30–20:30 / Fri 10:30–20:30, at :30 past each hour | Watchdog. It looks for this week's marker in `#tech-support` since Monday 07:00, or for next week's marker in the incoming person's DM since Friday 08:00. If the marker is there, it does nothing. If it's missing, it sends the message itself (the Monday post also sets the topic) and DMs the admins: *"hadn't gone out by 9:30, so the on-call Worker sent it directly"*. |

- **Fails closed.** If the Worker can't read the Slack history, it doesn't
  post, because a duplicate is worse than a delay. It DMs the admins
  instead and retries the next hour.
- **Alerts at most once a day for each problem**, so an expired token
  doesn't DM you every hour. An alert counts only once it has actually been
  delivered. If Slack was down, the next run tries again.
- **Runs at :30, apart from the senders at :00.** GitHub's schedule and
  cron-job.org fire on the hour, and the watchdog checks Slack history again
  just before sending. A double post would need a GitHub run to check
  history at the same second, which is very unlikely. Without a lock
  spanning GitHub and Cloudflare, it can't be ruled out completely.
- **The dispatch needs `GITHUB_DISPATCH_TOKEN`**, a fine-grained PAT for
  this repo only, with **Actions: Read and write**. Store it with
  `npx wrangler secret put GITHUB_DISPATCH_TOKEN`. It's optional: without
  it, the dispatch step is skipped and the watchdog still guarantees
  delivery, at most two hours late. If the dispatch fails, for example with
  a 401 from an expired token, the admins get a DM telling them so.
- The watchdog's text matches `post_oncall.build_message` and
  `oncall_reminder.build_message` exactly. `worker/test/scheduled.test.ts`
  pins this, so if you change one, change the other.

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
   | `commands` | The `/oncall` slash command |
   | `users:read` | Getting the name of an `@mentioned` person who isn't on the team |

   Invite the bot to `#tech-support`. **After adding a scope, reinstall the
   app** and update the secret. A token only carries the scopes it had when
   the app was installed.

2. **Add the token as a GitHub Actions secret** named `SLACK_BOT_TOKEN`
   (Settings → Secrets and variables → Actions).

3. **Set up the Worker** as described in
   [Setting up the Worker](#setting-up-the-worker-one-time). Set the starting
   team with `/oncall team order …`, or edit `SEED` before the first deploy.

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

```bash
cd worker && npm ci && npm test
```

There are 49 Python tests and 71 Worker tests at the time of writing. None
of them need a Slack token, a Cloudflare account or network access: Slack,
the Worker, KV and the clock are all faked.

| File | Covers |
|---|---|
| `test_oncall_config.py` | Week boundaries, the `/api/schedule` request (URL, token, params), and raising when the Worker errors, isn't configured, or has nobody on a week |
| `worker/test/rotation.test.ts` | Dates and ISO week markers (checked against Python's), the seeded live schedule, overrides, diffs, pruning, and `team` changes keeping the current week |
| `worker/test/commands.test.ts` | Every `/oncall` command: week and person parsing, admin-only changes, no-ops, undo and history |
| `worker/test/scheduled.test.ts` | The cron: dispatch at the right Beirut hour in winter and summer, no inputs sent, the watchdog window (at :30 only), posting only when the marker is missing, **message text identical to the Python scripts**, failing closed on a history error, alerting at most once a day but retrying an alert that wasn't delivered, and the "nobody next week" case |
| `worker/test/index.test.ts` | Slack signature checks, saving to KV, the announcement (with no week marker), topic and DMs, failure reporting, and `/api/schedule` auth and parameters |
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

**The wrong person was announced.** Run `/oncall` and `/oncall history`.
If the schedule is right now but the post was wrong, it was changed after
the post went out. The change announcement in `#tech-support` is the
correction. If the schedule itself is wrong, fix it with `/oncall set` or
`/oncall undo`.

**`On-call Worker returned HTTP …` or `ONCALL_API_URL and ONCALL_API_TOKEN
must be set`.** The run couldn't ask the Worker, so it failed rather than
guess. Check the `ONCALL_API_URL` variable and `ONCALL_API_TOKEN` secret in
the repo settings, check that the token matches the Worker's
(`npx wrangler secret put ONCALL_API_TOKEN` to reset it), and check that
the Worker is up (`/health`). The next scheduled run retries.

**`/oncall` says "dispatch_failed" or doesn't answer.** Slack couldn't reach
the Worker, or the Worker rejected the signature. Check the request URL in
the Slack app's slash command settings and the `SLACK_SIGNING_SECRET`
Worker secret. `npx wrangler tail` shows live requests and errors.

**`missing_scope` error.** The error shows the `needed` and `provided`
scopes. If `needed` is already ticked in the Slack app config, the token is
older than the scope: reinstall the app and update `SLACK_BOT_TOKEN`.

**`channel_not_found` or `not_in_channel`.** The bot isn't in the channel,
or `CHANNEL` in `post_oncall.py` doesn't match the channel's name. Invite
the bot with `/invite @<bot name>`.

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

- **A GitHub Actions outage delays the message by up to two hours.** The
  Worker's watchdog sends it then (see
  [The Worker's backup trigger and watchdog](#the-workers-backup-trigger-and-watchdog)).
  For a message to be missed entirely, GitHub Actions, cron-job.org and the
  Cloudflare Worker would all have to fail on the same day.
- **Both PATs expire**: cron-job.org's and the Worker's
  `GITHUB_DISPATCH_TOKEN`. Either one alone failing still leaves the other
  trigger, the GitHub `schedule` and the watchdog. The Worker DMs the admins
  when its dispatch fails, so put the expiry dates in a calendar anyway.
- **Actions minutes.** The backup schedule is deliberately infrequent to
  stay well inside the private-repo free quota (see above). If this repo's
  Actions usage grows for other reasons, redo that sum.
- **Alerting is a Slack DM to the admins**, from the Worker, when its
  dispatch fails, when it had to send a message itself, or when it couldn't
  check Slack. Failed GitHub runs also send GitHub's failed-run email.
  Nothing pages anyone beyond that.
- **The Worker is a dependency of the weekly runs.** If it's down, or the
  token is wrong, the Monday post and Friday reminder fail loudly and retry
  on the next run, rather than guessing who is on call.
- **KV is eventually consistent.** Another Cloudflare location can take up
  to about 60 seconds to see a change, so a GitHub run that lands in that
  window might read the old schedule. The change announcement has already
  gone out by then. Rerun the workflow if it matters.
- **Admins are set in `wrangler.toml`**, so adding one needs a deploy. This
  is on purpose.

## Contributing

1. Branch off `main`. Don't push to it directly.
2. Make the change. Schedule changes don't go through code: use `/oncall`.
3. Run `pytest -q` and, for Worker changes, `cd worker && npm test`, then
   open a PR. `tests.yml` runs both.
4. Merge. The Python scripts pick the change up from `main`. Worker changes
   also need `cd worker && npx wrangler deploy`.

Code style: plain standard-library Python plus `requests`, with no framework.
The Worker is plain TypeScript with no dependencies beyond the Workers
runtime.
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
| 2026-12 | The schedule moves to a Cloudflare Worker. Changes are made from Slack with `/oncall` (admin-only, announced in `#tech-support`, with history and undo) instead of PRs to `oncall_config.py`. |
| 2026-12-15 | The Worker gets its own cron: a second on-time trigger, and a watchdog that sends a missed Monday post or Friday reminder itself and DMs the admins. |
