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
- [Roster from a Slack user group](#roster-from-a-slack-user-group)
- [Repo layout](#repo-layout)
- [Setup](#setup)
- [Running locally](#running-locally)
- [Scheduling and the external cron trigger](#scheduling-and-the-external-cron-trigger)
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

Each workflow has **two independent triggers**:

1. **An external cron service (cron-job.org) — the primary, punctual one.**
   It calls GitHub's `workflow_dispatch` API at the exact target time. A
   dispatch runs essentially immediately, unlike GitHub's own `schedule`.
2. **GitHub's `schedule` — a twice-daily backup**, in case the external
   service is down or its token expires.

Both paths run the same due-check and duplicate-check, so extra triggers
from either source are harmless — see
[Scheduling](#scheduling-and-the-external-cron-trigger).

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

**The schedule.** An external cron service fires the real trigger on time
(see [Scheduling](#scheduling-and-the-external-cron-trigger)); GitHub's own
`schedule` is kept as a twice-daily backup so the bot still self-heals if
that service is down. Backup runs are cheap: ~120 runs/month across both
workflows, ~6% of the private-repo free Actions quota (each run bills a
minimum of 1 full minute regardless of its actual ~10–15s runtime, so cost
is driven by run *count* — an earlier hourly version of this design would
have burned ~73% of the account's whole quota on this bot alone).

**Dedup.** `slack_utils.already_announced()` scans Slack history since the
gate's own target moment (not a fixed "last N messages" page) for a
`_Week N-YYYY_` marker embedded in every message, paginating through
everything since then. A fixed-size page stops being reliable once the due
window can legitimately stay open for a week — a busy channel could scroll
the marker out of view and cause a duplicate post on every subsequent run.

**Dedup failures are loud, not silent.** `already_announced()` *raises* if
Slack's history API errors, rather than assuming "not posted yet" and
posting. This matters: on **2026-09-01** the channel was passed by `#name`
where `conversations.history` requires an ID, every check failed with
`channel_not_found`, and the old fail-open behaviour reposted on every run
for a day. Failing loudly means the workflow run fails (GitHub emails repo
admins) while the next run retries — a transient error costs a few hours'
delay instead of a spam flood or a silent miss. Anything calling it must
pass a real channel ID; `post_oncall.py` resolves `#tech-support` once via
`resolve_channel_id()` before any of the checks.

**Concurrency.** Both workflows declare a `concurrency` group scoped by
`${{ github.ref }}`, so two runs landing close together (more likely now
that they run several times a day) queue instead of racing each other into
a duplicate post, and a manual test run on a feature branch can't delay the
real scheduled run on `main`.

**Only `force: true` skips the checks.** `workflow_dispatch` is a *routine*
trigger now (the external cron uses it), so dispatched runs go through the
same due-check and duplicate-check as everything else. The workflows expose
a `force` boolean input, passed to the scripts as `FORCE_POST`, that skips
both — that's the human testing escape hatch, and ticking it **will** send a
duplicate if this week's message already went out. Leave it off unless you
mean it.

## Scheduling and the external cron trigger

GitHub's `schedule` trigger is explicitly best-effort — the 2026-08-31
incident above was GitHub simply not running the workflow when it should
have. `workflow_dispatch`, by contrast, runs essentially immediately. So the
punctual trigger is an external cron service calling the dispatch API, and
GitHub's own `schedule` is demoted to a cheap backup.

### Setting up cron-job.org

[cron-job.org](https://cron-job.org) is free and needs no payment details.
Any equivalent service (EasyCron, Zapier Schedule, an always-on box running
`curl`) works the same way.

**1. Create a GitHub token.** A fine-grained personal access token scoped to
just this repository, with **Actions: Read and write** permission. That is
the only permission it needs — it cannot read your code or push commits.

**2. Create the two cron jobs.** Either run the helper script, which creates
both from cron-job.org's API (get the API key from cron-job.org → Settings →
API):

```bash
export CRONJOB_API_KEY=...    # cron-job.org API key
export GITHUB_PAT=...         # the token from step 1

python3 scripts/setup_cron_jobs.py --dry-run   # inspect the payloads first
python3 scripts/setup_cron_jobs.py             # create them
```

The script is safe to re-run — it skips jobs whose title already exists, so
you can't end up with duplicate triggers posting twice. Or set them up by
hand in the cron-job.org UI, one per workflow:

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

Note the body deliberately sends **no `inputs`** — so `force` stays at its
default `false` and the run respects the duplicate check. Never add
`"inputs": {"force": true}` to a recurring job; that would repost on every
single trigger.

A successful dispatch returns **HTTP 204 No Content** with an empty body.
Configure the job to treat any non-2xx as a failure and email you.

**3. Verify** by checking the Actions tab for a run with event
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

This runs the workflow immediately; it will still no-op if the message
already went out this week, which is the intended behaviour.

### If the token expires

Fine-grained PATs expire. When one does, the cron job starts returning 401
and the punctual trigger silently stops — but GitHub's twice-daily backup
`schedule` still delivers the message (late, not never). Set a calendar
reminder for the token's expiry, and set cron-job.org to email you on
failure.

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

- **`ONCALL_USERGROUP`** — set this to a Slack user group handle (e.g.
  `"tech-support-oncall"`) and the roster is read **live from Slack on every
  run**: people join or leave the rotation by being added to or removed from
  that group, with no code change, no PR, no deploy. Leave it `None` to use
  the static `TEAM` list below. See
  [Roster from a Slack user group](#roster-from-a-slack-user-group).
- **`TEAM`** — the rotation order, used when `ONCALL_USERGROUP` is `None`.
  Adding, removing, or reordering people changes who's on call for every
  future week (past weeks are unaffected, since the rotation is computed
  from `ROTATION_START`, not stored).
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

## Roster from a Slack user group

By default the rotation lives in `TEAM` in `oncall_config.py`, so a joiner or
leaver means editing the repo. Setting `ONCALL_USERGROUP` instead reads the
roster live from a Slack user group on every run — after that, team changes
happen entirely in Slack and this repo never needs touching for them.

### Enabling it

**1. Create the user group in Slack** (Slack → People → User groups → Create).
Give it a handle like `tech-support-oncall` and add the people in the
rotation. *Note: user groups require a paid Slack plan.*

**2. Add two bot scopes** at api.slack.com/apps → OAuth & Permissions →
Bot Token Scopes:

- `usergroups:read` — to list the group and its members
- `users:read` — to resolve member IDs to display names

Then **Reinstall to Workspace** (scopes don't reach the token until you do)
and update the `SLACK_BOT_TOKEN` secret if the token changed.

**3. Set the handle** in `oncall_config.py`:

```python
ONCALL_USERGROUP = "tech-support-oncall"
```

**4. Realign the rotation anchor — don't skip this.** Members come back
sorted by Slack user ID, which is almost certainly a different order than
your handwritten `TEAM` list, so the same week would land on a different
person and someone's turn gets skipped. For the current three-person team,
the equivalent anchor is:

```python
ROTATION_START = date(2026, 7, 27)   # was date(2026, 8, 3)
```

Verify before merging — this prints who's on call under both settings:

```bash
python3 -c "
from datetime import date, timedelta
import oncall_config as cfg
team = sorted(cfg.TEAM, key=lambda p: p['slack_user_id'])
for i in range(5):
    wk = date.today() + timedelta(days=7*i)
    print(wk, cfg.get_person_for_week(cfg.get_week_start(wk), team)['name'])
"
```

### Ordering, and what changes when someone joins

The roster is sorted by Slack user ID. That order is arbitrary but *stable* —
it doesn't shuffle between runs, and it survives display-name changes. Slack
user groups are an unordered set, so some deterministic ordering has to be
imposed; sorting by ID is the one that never moves on its own.

When someone joins or leaves, the rotation re-derives from the new list, so
upcoming assignments shift. That's unavoidable with any dynamic roster — but
`OVERRIDES` still lets you pin a specific week to a specific person if a
handoff lands awkwardly.

### Failure behaviour

If Slack can't be reached, the group handle doesn't exist, or the group is
empty, the run **fails loudly** rather than guessing or posting "nobody".
The catch-up gate means the next run retries, so it's a delay, not a miss.
The trade-off to be aware of: the roster becomes a runtime dependency rather
than a value baked into the repo.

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
| `scripts/setup_cron_jobs.py` | One-shot helper that creates both cron-job.org trigger jobs via their API |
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
# Normal run: respects the due-check and duplicate-check, so it will
# no-op if this week's message already went out. Safe to run any time.
gh workflow run oncall.yml
gh workflow run oncall-reminder.yml

# Forced run: skips both checks and posts immediately. WILL create a
# duplicate if the message already went out this week.
gh workflow run oncall.yml -f force=true
```

In the UI, "Run workflow" shows the same `force` checkbox, unticked by
default. Leave it unticked unless you specifically want to re-send.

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

**A duplicate was posted.** Either someone ran the workflow with
`force: true` (which skips the duplicate check by design), or a recurring
external cron job was misconfigured to send `"inputs": {"force": true}` —
check its request body and remove the `inputs` entirely. Open the offending
run's log: a forced run prints `force=true - posting immediately, skipping
the due and duplicate checks.`

**Scheduled runs stopped entirely, with no runs at all in the Actions
history for 2+ months.** GitHub auto-disables `schedule` triggers on a repo
after 60 days with no repository activity. `keepalive.yml` exists
specifically to prevent this with a monthly commit — if it's somehow
stopped running too (e.g. it was disabled manually, or `permissions:
contents: write` was removed), re-enable it from the Actions tab.

## Known limitations

- **Execution still happens on GitHub Actions.** The external cron service
  makes the *trigger* punctual and independent, but the job itself still
  runs on GitHub's infrastructure — a GitHub Actions outage still delays
  delivery (the catch-up design then delivers late rather than never).
  Fully removing that dependency means running the scripts somewhere else
  entirely (Cloud Run, Lambda, a Worker), which is a bigger change than
  this bot has needed so far.
- **The external trigger has its own failure modes**: an expired PAT, a
  deleted cron job, or cron-job.org itself being down. GitHub's twice-daily
  backup `schedule` covers all three — you'd get the message late, not
  never. Enable failure emails on the cron job so you find out.
- **Actions-minute budget.** The backup schedule is deliberately
  low-frequency against the private-repo free-tier quota (see above). If
  this repo's Actions usage grows for unrelated reasons, revisit that math.
- **Slack API failures aren't paged anywhere beyond GitHub's default
  failed-run email to repo admins.** A bad token or revoked scope now fails
  the run loudly (rather than silently posting duplicates), but there's no
  independent alerting channel.
