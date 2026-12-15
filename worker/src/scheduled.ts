/**
 * Cloudflare Cron Trigger: a second, independent path for the two weekly
 * notifications, so a missed one needs GitHub Actions AND cron-job.org
 * AND this Worker to all fail.
 *
 * wrangler.toml fires this at :00 and :30 past every hour on Mondays and
 * Fridays (UTC). Each run works out the local time in LOCAL_TZ and:
 *
 *   1. At :00 of the target hour (Mon 07:00, Fri 08:00) it dispatches the
 *      GitHub workflow - the same thing cron-job.org does. The workflow's
 *      own due and duplicate checks make a double trigger harmless.
 *   2. At :30 past each hour from WATCHDOG_DELAY_HOURS after the target
 *      until WATCHDOG_LAST_HOUR, it checks Slack for that week's marker. If
 *      the message still hasn't gone out, it sends it itself (same text and
 *      marker as the Python script) and DMs the admins.
 *
 * The watchdog runs at :30 because GitHub's schedule and cron-job.org fire
 * at :00: keeping the two senders apart, plus a second history check right
 * before sending, makes a double post (both seeing "no marker" at once)
 * very unlikely. There's no lock across GitHub and Cloudflare to make it
 * impossible.
 *
 * Every Slack check fails closed: if the history can't be read, nothing is
 * posted (a duplicate is worse than a delay); the admins are told instead,
 * and the next hourly run tries again.
 */
import { type Day, formatLongDay, localParts, weekMarker, zonedToUtcMs } from "./dates";
import type { Env } from "./index";
import { assignment } from "./rotation";
import { SlackClient } from "./slack";
import { loadState } from "./store";

export const WATCHDOG_DELAY_HOURS = 2;
export const WATCHDOG_LAST_HOUR = 20;

interface Job {
  kind: "post" | "reminder";
  /** 0 = Monday ... 6 = Sunday */
  weekday: number;
  hour: number;
  workflow: string;
}

export const JOBS: Job[] = [
  { kind: "post", weekday: 0, hour: 7, workflow: "oncall.yml" }, // TARGET_LOCAL_HOUR in post_oncall.py
  { kind: "reminder", weekday: 4, hour: 8, workflow: "oncall-reminder.yml" }, // TARGET_LOCAL_HOUR in oncall_reminder.py
];

/** Same text as post_oncall.build_message, marker included. */
export function buildWeeklyPost(monday: Day, currentId: string, nextName: string): string {
  return [
    ":calendar: *Tech Support On-Call Schedule*",
    `${formatLongDay(monday)} - ${formatLongDay(monday + 6)}`,
    "",
    `This week: <@${currentId}>`,
    `Next week: ${nextName}`,
    "",
    `_${weekMarker(monday)}_`,
  ].join("\n");
}

/** Same text as oncall_reminder.build_message, marker included. */
export function buildReminder(upcomingMonday: Day): string {
  return [
    ":calendar: *Tech Support On-Call Schedule*",
    `${formatLongDay(upcomingMonday)} - ${formatLongDay(upcomingMonday + 6)}`,
    "",
    "You're on call starting Monday.",
    "",
    `_${weekMarker(upcomingMonday)}_`,
  ].join("\n");
}

function adminIds(env: Env): string[] {
  return (env.ADMIN_USER_IDS ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

/** DMs the admins, at most once per `key` per day (so a broken token doesn't page you hourly). */
async function alertAdmins(env: Env, slack: SlackClient, key: string, text: string): Promise<void> {
  const flag = `alert:${key}`;
  if (await env.ONCALL.get(flag)) return;
  let delivered = false;
  for (const id of adminIds(env)) {
    try {
      await slack.postMessage(await slack.openDm(id), text);
      delivered = true;
    } catch (e) {
      console.error("could not alert admin", id, e);
    }
  }
  // Only stop alerting once an alert actually reached someone; if Slack itself
  // was down, the next run tries again instead of staying silent all day.
  if (delivered) await env.ONCALL.put(flag, "1", { expirationTtl: 2 * 86_400 });
}

export async function dispatchWorkflow(env: Env, workflow: string): Promise<void> {
  const resp = await fetch(
    `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${workflow}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_DISPATCH_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "techsupport-oncall-worker",
        "Content-Type": "application/json",
      },
      // No inputs: force stays false, so the run goes through the due and duplicate checks.
      body: JSON.stringify({ ref: "main" }),
    },
  );
  if (resp.status !== 204) {
    throw new Error(`GitHub returned HTTP ${resp.status}: ${(await resp.text()).slice(0, 200)}`);
  }
}

/** What the watchdog did: nothing (already sent), or sent it, with an optional note for the admins. */
type WatchdogResult = { sent: false } | { sent: true; note?: string };

/** Monday post: sends it (and sets the topic) unless this week's marker is already in the channel. */
async function ensureWeeklyPost(env: Env, slack: SlackClient, today: Day, job: Job): Promise<WatchdogResult> {
  const monday = today; // only called on Mondays
  const marker = weekMarker(monday);
  const since = zonedToUtcMs(monday, job.hour, env.LOCAL_TZ) / 1000;
  const channelId = await slack.resolveChannelId(env.CHANNEL);
  if (await slack.hasMessageSince(channelId, marker, since)) return { sent: false };

  const state = await loadState(env.ONCALL);
  const current = assignment(state, monday).person;
  const next = assignment(state, monday + 7).person;
  if (!current) throw new Error("nobody is on call this week - fix it with /oncall");
  // Re-check right before sending, to shrink the window for a GitHub run that started meanwhile.
  if (await slack.hasMessageSince(channelId, marker, since)) return { sent: false };
  await slack.postMessage(channelId, buildWeeklyPost(monday, current.slack_user_id, next?.name ?? "nobody"));
  try {
    await slack.setTopic(channelId, `On-call: ${current.name}`);
  } catch (e) {
    console.error("topic update failed", e);
  }
  return next
    ? { sent: true }
    : {
        sent: true,
        note: "Nobody is on call next week, which also makes the GitHub run fail on purpose. Fix it with `/oncall set next <person>`.",
      };
}

/** Friday reminder: DMs next week's person unless that week's marker is already in their DM since 08:00. */
async function ensureReminder(env: Env, slack: SlackClient, today: Day, job: Job): Promise<WatchdogResult> {
  const upcoming = today + 3; // only called on Fridays
  const marker = weekMarker(upcoming);
  const since = zonedToUtcMs(today, job.hour, env.LOCAL_TZ) / 1000;
  const state = await loadState(env.ONCALL);
  const person = assignment(state, upcoming).person;
  if (!person) throw new Error("nobody is on call next week - fix it with /oncall");
  const dm = await slack.openDm(person.slack_user_id);
  if (await slack.hasMessageSince(dm, marker, since)) return { sent: false };
  if (await slack.hasMessageSince(dm, marker, since)) return { sent: false }; // re-check, as above
  await slack.postMessage(dm, buildReminder(upcoming));
  return { sent: true };
}

export async function runScheduled(env: Env, now: Date): Promise<void> {
  const { day, weekday, hour } = localParts(env.LOCAL_TZ, now);
  // Beirut is a whole-hour offset from UTC, so the UTC minute is the local minute.
  const firstHalf = now.getUTCMinutes() < 30;
  const slack = new SlackClient(env.SLACK_BOT_TOKEN);

  for (const job of JOBS) {
    if (weekday !== job.weekday) continue;
    const label = job.kind === "post" ? "Monday #tech-support post" : "Friday on-call reminder DM";

    if (hour === job.hour && firstHalf) {
      if (!env.GITHUB_DISPATCH_TOKEN) {
        console.log(`no GITHUB_DISPATCH_TOKEN; not dispatching ${job.workflow} (the watchdog still covers it)`);
      } else {
        try {
          await dispatchWorkflow(env, job.workflow);
          console.log(`dispatched ${job.workflow}`);
        } catch (e) {
          await alertAdmins(
            env,
            slack,
            `${job.kind}:dispatch:${day}`,
            `:warning: The on-call Worker couldn't start the *${job.workflow}* GitHub workflow for the ${label}: ${e instanceof Error ? e.message : e}. ` +
              `I'll check at ${job.hour + WATCHDOG_DELAY_HOURS}:30 and send it myself if it hasn't gone out. ` +
              "If this says 401, the Worker's GITHUB_DISPATCH_TOKEN has expired.",
          );
        }
      }
    }

    if (!firstHalf && hour >= job.hour + WATCHDOG_DELAY_HOURS && hour <= WATCHDOG_LAST_HOUR) {
      try {
        const result =
          job.kind === "post" ? await ensureWeeklyPost(env, slack, day, job) : await ensureReminder(env, slack, day, job);
        if (result.sent) {
          console.log(`watchdog sent the ${label}`);
          await alertAdmins(
            env,
            slack,
            `${job.kind}:fallback:${day}`,
            `:rotating_light: The ${label} hadn't gone out by ${hour}:30, so the on-call Worker sent it directly. ` +
              (result.note ??
                "GitHub Actions and cron-job.org both missed it: check the Actions tab and cron-job.org's job history."),
          );
        }
      } catch (e) {
        console.error("watchdog failed", e);
        await alertAdmins(
          env,
          slack,
          `${job.kind}:watchdog-error:${day}`,
          `:warning: The on-call Worker couldn't check whether the ${label} went out: ${e instanceof Error ? e.message : e}. ` +
            (hour < WATCHDOG_LAST_HOUR
              ? `It will retry every hour until ${WATCHDOG_LAST_HOUR}:30. `
              : "That was the last check today, so please check by hand. ") +
            "Nothing was posted, to avoid a duplicate.",
        );
      }
    }
  }
}
