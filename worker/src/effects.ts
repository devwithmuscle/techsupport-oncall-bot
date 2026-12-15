/**
 * What happens in Slack after a schedule change has been saved: an
 * announcement in #tech-support, the channel topic if this week's person
 * changed, and DMs to whoever is gaining or losing this week or next week.
 */
import { type Day, formatWeek, mondayOf, parseISODate, weekMarker } from "./dates";
import { describeChange } from "./commands";
import type { HistoryEntry, WeekChange } from "./rotation";
import type { SlackClient } from "./slack";

const ANNOUNCED_WEEKS = 8;

/**
 * Deliberately contains no "Week N-YYYY" marker: post_oncall.py looks for
 * that marker in #tech-support to decide whether the Monday post already
 * went out, so a marker here could suppress it.
 */
export function buildAnnouncement(entry: HistoryEntry, thisWeek: Day): string {
  const lines = [`:arrows_counterclockwise: *On-call schedule changed* by <@${entry.by}>`, entry.summary];
  for (const change of entry.changes.slice(0, ANNOUNCED_WEEKS)) lines.push(`- ${describeChange(change, thisWeek)}`);
  if (entry.changes.length > ANNOUNCED_WEEKS) lines.push(`- ...and ${entry.changes.length - ANNOUNCED_WEEKS} more weeks`);
  const now = entry.changes.find((c) => parseISODate(c.week) === thisWeek);
  if (now?.to) lines.push(`On call now: <@${now.to.slack_user_id}>`);
  lines.push("_`/oncall` shows the full schedule._");
  return lines.join("\n");
}

/**
 * Carries the week marker on purpose: oncall_reminder.py checks the
 * incoming person's DMs for it, so this message counts as their reminder
 * and they don't get a second one for the same week.
 */
export function buildIncomingDm(change: WeekChange, thisWeek: Day, by: string): string {
  const week = parseISODate(change.week);
  const when = week === thisWeek ? "You're now on call *this week*" : "You're on call starting Monday";
  return [
    ":calendar: *Tech Support On-Call Schedule*",
    formatWeek(week),
    "",
    `${when} (schedule changed by <@${by}>).`,
    "",
    `_${weekMarker(week)}_`,
  ].join("\n");
}

/** No marker: this person is no longer on call that week. */
export function buildOutgoingDm(change: WeekChange, thisWeek: Day, by: string): string {
  const week = parseISODate(change.week);
  const label = week === thisWeek ? "this week" : "next week";
  const cover = change.to ? `${change.to.name} is covering` : "nobody is assigned yet";
  return `:information_source: You're no longer on call ${label} (${formatWeek(week)}): ${cover}. Changed by <@${by}>.`;
}

/** Runs every effect it can; returns the ones that failed (empty when all went out). */
export async function announceChange(
  slack: SlackClient,
  channel: string,
  entry: HistoryEntry,
  today: Day,
): Promise<string[]> {
  const errors: string[] = [];
  const attempt = async (what: string, fn: () => Promise<unknown>) => {
    try {
      await fn();
    } catch (e) {
      errors.push(`${what}: ${e instanceof Error ? e.message : String(e)}`);
    }
  };
  const thisWeek = mondayOf(today);

  let channelId: string | undefined;
  await attempt("finding the channel", async () => {
    channelId = await slack.resolveChannelId(channel);
  });
  if (channelId) {
    await attempt(`announcing in ${channel}`, () => slack.postMessage(channelId!, buildAnnouncement(entry, thisWeek)));
  }

  for (const change of entry.changes) {
    const week = parseISODate(change.week);
    if (week !== thisWeek && week !== thisWeek + 7) continue;
    if (week === thisWeek && channelId) {
      await attempt("updating the channel topic", () =>
        slack.setTopic(channelId!, `On-call: ${change.to ? change.to.name : "nobody"}`),
      );
    }
    if (change.to) {
      const to = change.to;
      await attempt(`DMing ${to.name}`, async () =>
        slack.postMessage(await slack.openDm(to.slack_user_id), buildIncomingDm(change, thisWeek, entry.by)),
      );
    }
    if (change.from) {
      const from = change.from;
      await attempt(`DMing ${from.name}`, async () =>
        slack.postMessage(await slack.openDm(from.slack_user_id), buildOutgoingDm(change, thisWeek, entry.by)),
      );
    }
  }
  return errors;
}
