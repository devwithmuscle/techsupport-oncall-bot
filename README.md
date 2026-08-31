# techsupport-oncall-bot

A serverless Slack bot, built entirely on GitHub Actions, that runs the tech
support on-call rotation for a 3-person team:

- **Monday morning** — posts the week's on-call schedule to `#tech-support`
  and updates the channel topic.
- **Friday morning** — DMs the person going on call *next* week a heads-up.

There is no server, database, or hosting to manage. The rotation itself
lives in one Python file (`oncall_config.py`); everything else is two small
scripts triggered on a schedule by GitHub Actions, talking directly to the
Slack Web API.

## Table of contents

- [How it works](#how-it-works)
- [Why it's built this way (the reliability design)](#why-its-built-this-way-the-reliability-design)
- [Rotation configuration](#rotation-configuration)
- [Repo layout](#repo-layout)
- [Setup](#setup)
- [Running locally](#running-locally)
- [Manually triggering a run](#manually-triggering-a-run)
- [Message format](#message-format)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)

## How it works

Two independent GitHub Actions workflows, each wrapping one Python script:

| Workflow | Script | Does |
|---|---|---|
| `.github/workflows/oncall.yml` ("Post weekly on-call") | `post_oncall.py` | Posts the schedule to `#tech-support` and sets the channel topic to `On-call: <name>` |
| `.github/workflows/oncall-reminder.yml` ("DM upcoming on-call reminder") | `oncall_reminder.py` | DMs next week's on-call person a heads-up |

Both workflows are scheduled to run **every 3 hours, every day** (not just
on their nominal Monday/Friday). That's intentional, not sloppy cron syntax
— see the next section for why.

Two more workflows support the above but don't touch Slack:

| Workflow | Does |
|---|---|
| `.github/workflows/tests.yml` | Runs `pytest -q` on every push and PR |
| `.github/workflows/keepalive.yml` | Makes a trivial monthly commit so GitHub doesn't auto-disable the `schedule` triggers above after 60 days of repo inactivity (see [Known limitations](#known-limitations)) |

## Why it's built this way (the reliability design)

**Incident, 2026-08-31**: the Monday on-call post silently didn't fire.
GitHub's `schedule` trigger is documented as *best-effort* — it can be
delayed or dropped during periods of high load, with no retry or backfill on
GitHub's side. That day, all four of the workflow's scheduled attempts were
dropped, and the one very-late run that did eventually fire still skipped,
because the gate at the time required landing in one *exact* hour. The
message never went out, and nothing surfaced the failure.

The design was rebuilt around one principle: **a scheduled run that fires
late, or a day that gets entirely dropped, must still deliver the message —
just later — instead of silently giving up.**

**The gate.** Both scripts ask "has the target moment passed, and have I not
already sent this yet?" (`slack_utils.due_and_unannounced`) instead of "is it
*exactly* the target hour right now?". Once due, that stays true until the
message is actually sent — checked against Slack's own message history, not
a self-maintained flag — so any run that executes, whenever that is, catches
up. `post_oncall.py`'s catch-up window is the full week; `oncall_reminder.py`
checks two candidate weeks each run (this week's own reminder — whose
trigger Friday, by definition, is always already in the past once you're
inside that week, even on the Monday itself — and next week's, once its
Friday has arrived) so it doesn't lose a reminder at the Friday→Monday
boundary the way a naive "always look at the *next* Monday" calculation
would.

**The schedule.** Every 3 hours, every day — not just Monday/Friday — so a
dropped attempt gets several more chances the same day, and a day that's
entirely missed still gets caught by the next successful run, any day after.
Every 3 hours (not hourly) is a deliberate cost trade-off: this is a
**private** repo, so GitHub Actions minutes come out of the account's
2,000 min/month free quota, and each run bills a minimum of 1 full minute
regardless of its actual ~10–15s runtime — cost is driven by run *count*.
Hourly across both workflows would burn ~1,460 min/month (~73% of the whole
account's quota) on this bot alone; every 3 hours cuts that to ~24%, at the
cost of widening worst-case delivery delay from 1 hour to 3. If that
free quota were ever exhausted with no payment method on file, GitHub
doesn't charge you — it just **stops running workflows**, which would
silently reproduce the exact failure this design exists to prevent, for an
unrelated reason. Adjust the `cron:` schedule in both workflow files if you
want a different point on that trade-off.

**Dedup.** `slack_utils.already_announced()` scans Slack history since the
gate's own target moment (not a fixed "last N messages" page) for a
`_Week N-YYYY_` marker embedded in every message, paginating through
everything since then. A fixed-size page stops being reliable once the due
window can legitimately stay open for a week — a busy channel could scroll
the marker out of view and cause a duplicate post on every subsequent run.

**Concurrency.** Both workflows declare a `concurrency` group scoped by
`${{ github.ref }}`, so two runs landing close together (more likely now
that they run several times a day) queue instead of racing each other into
a duplicate post, and a manual test run on a feature branch can't delay the
real scheduled run on `main`.

**Manual runs skip all of the above.** Triggering either workflow via
`workflow_dispatch` posts immediately, with no due-check and no dedup check
— useful for testing, but be aware that manually triggering the *real*
workflow when this week's message has already gone out **will** send a
duplicate. Manual runs are for testing/catch-up, not routine use.

## Rotation configuration

Everything about who's on call lives in `oncall_config.py` — this is the one
file you'll actually edit as a maintainer.

```python
TEAM = [
    {"name": "Ralph Rizk",         "slack_user_id": "U0A9K9QTY2X"},
    {"name": "Ahmad Abdel Sater",  "slack_user_id": "U0ACRNBP04R"},
    {"name": "Hussein Yassine",    "slack_user_id": "U09G7RFKQDN"},
]

ROTATION_START = date(2026, 8, 3)  # Monday - Ralph's week

OVERRIDES = [
    # {"week_start": date(2026, 8, 17), "slack_user_id": "U0A9K9QTY2X"},
]

LOCAL_TZ = "Asia/Beirut"
```

- **`TEAM`** — the rotation order. Adding, removing, or reordering people
  changes who's on call for every future week (past weeks are unaffected,
  since the rotation is computed from `ROTATION_START`, not stored).
- **`ROTATION_START`** — the Monday of the first tracked rotation week, and
  who was on call that week. Every other week's person is computed as
  `TEAM[weeks_since_start % len(TEAM)]` — a pure round-robin, no state
  stored anywhere.
- **`OVERRIDES`** — for PTO, swaps, or one-off cover. Each entry pins a
  specific `week_start` (must be that week's Monday) to a specific
  `slack_user_id`, taking precedence over the normal rotation for that week
  only. The person must already exist in `TEAM` — pointing at an unknown ID
  raises an error rather than silently posting a broken `@mention`.
- **`LOCAL_TZ`** — an IANA timezone name (`zoneinfo`-compatible). Both
  scripts compute "today" and the target-hour gate against this timezone,
  not the GitHub Actions runner's (UTC) clock, so the Monday/Friday
  boundary is always evaluated in the team's actual local time, correctly
  across DST if the zone observes it.
- **Target times** — `TARGET_LOCAL_HOUR` is set separately in each script:
  `post_oncall.py` targets 07:00 on Monday, `oncall_reminder.py` targets
  08:00 on the preceding Friday. Change these directly in the scripts if the
  team wants a different time of day.

## Repo layout

| File | What it is |
|---|---|
| `oncall_config.py` | The rotation: team list, start date, overrides, timezone |
| `post_oncall.py` | Monday channel post + topic update |
| `oncall_reminder.py` | Friday DM reminder |
| `slack_utils.py` | Shared Slack API helpers and the due/dedup gate logic |
| `test_*.py` | pytest suite — one file per module above |
| `.github/workflows/oncall.yml` | Schedules `post_oncall.py` |
| `.github/workflows/oncall-reminder.yml` | Schedules `oncall_reminder.py` |
| `.github/workflows/tests.yml` | Runs the test suite on push/PR |
| `.github/workflows/keepalive.yml` | Monthly no-op commit to keep the schedules alive |
| `requirements.txt` | Pinned runtime dependency (`requests`) |
| `requirements-dev.txt` | Test dependencies (`requests`, `pytest`) |

## Setup

To run this against a real Slack workspace and channel:

1. **Create/configure a Slack app** with a bot token (`xoxb-...`) that has
   at minimum these OAuth scopes:
   - `chat:write` — post the announcement and the reminder
   - `im:write` — open a DM with the on-call person
   - `im:history` — check for a duplicate reminder already sent
   - `channels:history` and/or `groups:history` — check for a duplicate
     channel post (public vs. private channel)
   - `channels:read` and/or `groups:read` — resolve `#tech-support` to a
     channel ID
   - `channels:manage` and/or `groups:write.topic` — update the channel
     topic

   Invite the bot to `#tech-support` and (if it's a private channel) make
   sure the bot's scopes match private-channel equivalents above.

2. **Add the token as a GitHub Actions secret** named `SLACK_BOT_TOKEN` on
   this repo (Settings → Secrets and variables → Actions).

3. **Edit `oncall_config.py`** — set `TEAM`, `ROTATION_START`, and
   `LOCAL_TZ` for your team.

4. **Change `CHANNEL` in `post_oncall.py`** if you're not using
   `#tech-support`.

That's it — no infrastructure, no deploy step. The workflows pick up the
schedule as soon as they're on the default branch.

## Running locally

```bash
pip install -r requirements-dev.txt
pytest -q
```

The test suite (50 tests as of this writing) covers the rotation math, the
message formatting, the due/dedup gate logic, and — importantly — runs each
script's `main()` end-to-end against a simulated clock and mocked Slack
responses to prove the catch-up behavior actually works (e.g.
`test_post_oncall_catches_up_when_the_exact_hour_was_missed`,
`test_reminder_catches_up_on_monday_if_whole_weekend_was_missed`), not just
that the individual helper functions look right in isolation.

Running a script directly requires `SLACK_BOT_TOKEN` in the environment:

```bash
SLACK_BOT_TOKEN=xoxb-... python3 post_oncall.py
```

Without `GITHUB_EVENT_NAME=workflow_dispatch` set, this behaves like a real
scheduled run — subject to the due-gate and dedup check, so it may
legitimately print `Not due, or already posted...` and exit without posting.

## Manually triggering a run

Via the GitHub UI: **Actions** → select the workflow → **Run workflow**.

Via the CLI:

```bash
gh workflow run oncall.yml
gh workflow run oncall-reminder.yml
```

Manual runs always post immediately, bypassing both the due-gate and the
duplicate check (see the caution in
[Why it's built this way](#why-its-built-this-way-the-reliability-design)).
Use this to test against a scratch channel, or to force-deliver a message
right now — not as routine operation.

## Message format

Monday channel post (`post_oncall.py`):

```
:calendar: *Tech Support On-Call Schedule*
Monday, Aug 31 - Sunday, Sep 06

This week: <@U0ACRNBP04R>
Next week: Hussein Yassine

_Week 36-2026_
```

Friday DM reminder (`oncall_reminder.py`):

```
:calendar: *Tech Support On-Call Schedule*
Monday, Sep 07 - Sunday, Sep 13

You're on call starting Monday.

_Week 37-2026_
```

The channel post deliberately never uses `@channel`/`@here` — a broad ping
every single week trains people to mute or ignore it; tagging the on-call
person directly is enough. The trailing `_Week N-YYYY_` line is the dedup
marker `already_announced()` scans for on every run — kept as plain,
de-emphasized visible text (not hidden) so anyone reading the channel's raw
message history can see why a duplicate was or wasn't sent, without it being
the first thing people read.

## Troubleshooting

**The message didn't arrive.** Check the workflow's run log (Actions tab) —
both scripts print exactly why they didn't post:

- `Not due, or already posted for this rotation week (<target> <tz>), skipping.`
  — either it's genuinely not time yet, or it already went out; check the
  channel/DM history for the week's marker to tell which.
- `Nothing due, skipping.` (reminder only) — neither candidate week's Friday
  target has arrived yet.
- A Python traceback / `Slack API error: ...` — a real Slack API failure
  (bad token, missing scope, channel not found, etc.) failed the run
  outright; GitHub emails repo admins on failed workflow runs by default.

If none of that explains it, check whether the workflow ran at all — no
runs in the last several hours for either workflow means GitHub's scheduler
itself didn't fire, which the design self-heals from (see above) but is
worth knowing about if it happens repeatedly.

**A duplicate was posted.** Almost certainly a manual `workflow_dispatch`
trigger landing after the scheduled message had already gone out (manual
runs skip the dedup check by design). Check the run history's `event`
column (`schedule` vs. `workflow_dispatch`) for the runs around the
duplicate's timestamp.

**Scheduled runs stopped entirely, with no runs at all in the Actions
history for 2+ months.** GitHub auto-disables `schedule` triggers on a repo
after 60 days with no repository activity. `keepalive.yml` exists
specifically to prevent this with a monthly commit — if it's somehow
stopped running too (e.g. it was disabled manually, or `permissions:
contents: write` was removed), re-enable it from the Actions tab.

## Known limitations

- **Still fully dependent on GitHub Actions itself.** The catch-up design
  means *any* run that executes, however late, delivers the message — but
  it's still triggered exclusively by GitHub's own scheduler. There's no
  independent, external trigger. Closing that specific gap needs a second
  scheduler outside GitHub Actions (e.g. a third-party cron service hitting
  the GitHub API to fire `workflow_dispatch`) — not implemented here.
- **Actions-minute budget.** The every-3-hours schedule is a deliberate
  trade-off against the private-repo free-tier quota (see above). If this
  repo's Actions usage grows for unrelated reasons, revisit that math.
- **Slack API failures aren't paged anywhere beyond GitHub's default
  failed-run email to repo admins.** A long-lived bad token or revoked scope
  would keep failing silently-ish (retrying every 3 hours, so it self-heals
  once fixed) with no independent alert.
