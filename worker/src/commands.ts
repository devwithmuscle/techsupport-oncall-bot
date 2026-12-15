/**
 * /oncall command parsing and execution. Pure apart from the injected
 * lookupUser, so it is unit-tested without Slack or KV.
 */
import {
  type Day,
  formatTimestamp,
  formatWeek,
  fromYMD,
  mondayOf,
  parseISODate,
  toISODate,
  yearOf,
} from "./dates";
import {
  type HistoryEntry,
  type Person,
  type Rotation,
  type State,
  type WeekChange,
  DIFF_HORIZON_WEEKS,
  MAX_HISTORY,
  assignment,
  basePerson,
  changeMembers,
  diffSchedules,
  pruneOverrides,
  rotationOf,
  samePerson,
  scheduleFrom,
  setRotation,
} from "./rotation";

export class UserError extends Error {}

export interface CommandContext {
  /** Slack user ID of whoever ran the command. */
  userId: string;
  isAdmin: boolean;
  /** Slack user IDs allowed to change the schedule, for the "not allowed" reply. */
  adminIds: string[];
  now: Date;
  /** Today's date in the rotation's time zone. */
  today: Day;
  tz: string;
  /** Resolves a Slack user ID to a person (name from Slack's profile). */
  lookupUser: (slackUserId: string) => Promise<Person>;
}

export interface CommandResult {
  /** Shown only to the person who ran the command. */
  reply: string;
  /** Set only when the schedule changed: save it, then announce `entry`. */
  state?: State;
  entry?: HistoryEntry;
}

const DEFAULT_SCHEDULE_WEEKS = 8;
const MAX_SCHEDULE_WEEKS = 26;
const DEFAULT_HISTORY = 10;

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];

export const HELP = [
  "*/oncall* - tech-support on-call schedule",
  "",
  "*Anyone*",
  "`/oncall` - the next 8 weeks (`/oncall 12` for more)",
  "`/oncall team` - the rotation order",
  "`/oncall history` - recent changes (`/oncall history 25` for more)",
  "",
  "*Schedule admins*",
  "`/oncall set <week> <person>` - put someone on a week (anyone in Slack can cover)",
  "`/oncall swap <week> <week>` - swap who is on two weeks",
  "`/oncall clear <week>` - drop a manual change, back to the normal rotation",
  "`/oncall team add <person> [from <week>]` - join the rotation (goes last in the cycle)",
  "`/oncall team remove <person> [from <week>]` - leave the rotation",
  "`/oncall team order <person> <person> ... [from <week>]` - set the whole order; the first one takes `<week>`",
  "`/oncall undo` - revert the last change",
  "",
  "*<week>* is `this`, `next`, `+3` (3 weeks from now), `22-dec`, `dec-22` or `2026-12-22` (any day in the week works).",
  "*<person>* is a team member's name (`ahmad`) or an @mention.",
  "`team` changes start next week unless you add `from <week>`; whoever is on call before then stays on.",
  "Every change is announced in #tech-support, and the people affected this week or next get a DM.",
].join("\n");

/** Splits on whitespace, keeping Slack's <@U123|name> mentions whole. */
export function tokenize(text: string): string[] {
  return text.match(/<[^>]*>|\S+/g) ?? [];
}

export function parseWeek(token: string, today: Day): Day {
  const t = token.toLowerCase();
  const thisWeek = mondayOf(today);
  if (t === "this" || t === "now") return thisWeek;
  if (t === "next") return thisWeek + 7;
  const plus = /^\+(\d{1,2})$/.exec(t);
  if (plus) return thisWeek + 7 * Number(plus[1]);
  if (/^\d{4}-\d{2}-\d{2}$/.test(t)) {
    try {
      return mondayOf(parseISODate(t));
    } catch {
      throw new UserError(`\`${token}\` isn't a real date.`);
    }
  }
  const dayMonth = /^(\d{1,2})-?([a-z]{3})$/.exec(t);
  const monthDay = /^([a-z]{3})-?(\d{1,2})$/.exec(t);
  const parts = dayMonth ? { d: dayMonth[1], m: dayMonth[2] } : monthDay ? { d: monthDay[2], m: monthDay[1] } : null;
  if (parts) {
    const month = MONTHS.indexOf(parts.m) + 1;
    if (month === 0) throw new UserError(`\`${token}\`: unknown month \`${parts.m}\`.`);
    // No year given: the next time that date comes round (this week counts).
    for (const year of [yearOf(today), yearOf(today) + 1]) {
      let day: Day;
      try {
        day = fromYMD(year, month, Number(parts.d));
      } catch {
        throw new UserError(`\`${token}\` isn't a real date.`);
      }
      if (mondayOf(day) >= thisWeek) return mondayOf(day);
    }
  }
  throw new UserError(
    `\`${token}\` isn't a week I understand. Use \`this\`, \`next\`, \`+3\`, \`22-dec\` or \`2026-12-22\`.`,
  );
}

/** A week that a change may target: this week or later, within the next year. */
function parseUpcomingWeek(token: string, today: Day): Day {
  const week = parseWeek(token, today);
  const thisWeek = mondayOf(today);
  if (week < thisWeek) throw new UserError(`${formatWeek(week)} is in the past.`);
  if (week >= thisWeek + 7 * DIFF_HORIZON_WEEKS) {
    throw new UserError(`${formatWeek(week)} is more than a year away. Pick a week within the next ${DIFF_HORIZON_WEEKS}.`);
  }
  return week;
}

/** Everyone the schedule knows about: the team, plus anyone who has covered a week. */
function knownPeople(state: State): Person[] {
  const byId = new Map<string, Person>();
  for (const p of [...state.team, ...Object.values(state.overrides)]) {
    if (!byId.has(p.slack_user_id)) byId.set(p.slack_user_id, p);
  }
  return [...byId.values()];
}

export async function resolvePerson(token: string, state: State, ctx: CommandContext): Promise<Person> {
  const mention = /^<@([UW][A-Z0-9]+)(?:\|[^>]*)?>$/.exec(token);
  if (mention) {
    const known = knownPeople(state).find((p) => p.slack_user_id === mention[1]);
    return known ?? (await ctx.lookupUser(mention[1]));
  }
  const q = token.replace(/^@/, "").toLowerCase();
  const matches = knownPeople(state).filter((p) => {
    const name = p.name.toLowerCase();
    return name === q || name.split(/\s+/).includes(q) || name.startsWith(q);
  });
  if (matches.length === 1) return matches[0];
  if (matches.length > 1) {
    throw new UserError(`\`${token}\` matches ${matches.map((p) => p.name).join(", ")}. Be more specific.`);
  }
  throw new UserError(
    `I don't know \`${token}\`. Use a team member's name, or @mention them (pick them from Slack's suggestions).`,
  );
}

/** Splits trailing `from <week>` off a token list. */
function splitFrom(tokens: string[], today: Day): { rest: string[]; from: Day } {
  const at = tokens.findIndex((t) => t.toLowerCase() === "from");
  if (at === -1) return { rest: tokens, from: mondayOf(today) + 7 };
  if (at !== tokens.length - 2) throw new UserError("Put `from <week>` at the end, e.g. `from next`.");
  return { rest: tokens.slice(0, at), from: parseUpcomingWeek(tokens[at + 1], today) };
}

function parseCount(token: string | undefined, fallback: number, max: number): number {
  if (token === undefined) return fallback;
  if (!/^\d{1,3}$/.test(token) || Number(token) < 1) throw new UserError(`\`${token}\` isn't a number of weeks/entries.`);
  return Math.min(Number(token), max);
}

/** Sets or clears the override so `week` is covered by `person`. */
function putOnWeek(rot: Rotation, week: Day, person: Person): Rotation {
  const overrides = { ...rot.overrides };
  if (samePerson(basePerson(rot, week), person)) delete overrides[toISODate(week)];
  else overrides[toISODate(week)] = { ...person };
  return { ...rot, overrides };
}

/** "This week"/"Next week" labels only when `thisWeek` is given (not for history, where they'd be stale). */
function weekLabel(week: Day, thisWeek?: Day): string {
  if (thisWeek === undefined) return formatWeek(week);
  if (week === thisWeek) return `*This week* (${formatWeek(week)})`;
  if (week === thisWeek + 7) return `*Next week* (${formatWeek(week)})`;
  return formatWeek(week);
}

function nameOf(p: Person | null): string {
  return p ? p.name : "nobody";
}

export function describeChange(c: WeekChange, thisWeek?: Day): string {
  return `${weekLabel(parseISODate(c.week), thisWeek)}: ${nameOf(c.from)} → *${nameOf(c.to)}*`;
}

function renderSchedule(state: State, today: Day, weeks: number): string {
  const thisWeek = mondayOf(today);
  const lines = scheduleFrom(state, today, weeks).map((a) => {
    const note = a.source === "override" ? " _(changed)_" : "";
    return `- ${weekLabel(a.week, thisWeek)}: ${nameOf(a.person)}${note}`;
  });
  return [`:calendar: *On-call schedule, next ${weeks} weeks*`, ...lines].join("\n");
}

function renderTeam(state: State, today: Day): string {
  if (state.team.length === 0) return "The rotation is empty. Add people with `/oncall team add <person>`.";
  const thisWeek = mondayOf(today);
  const lines = state.team.map((p, i) => {
    // Their next turn under the plain rotation, from this week on.
    let turn = thisWeek;
    while (!samePerson(basePerson(state, turn), p)) turn += 7;
    return `${i + 1}. ${p.name} - next rotation week ${formatWeek(turn)}`;
  });
  return [
    "*Rotation order*",
    ...lines,
    "_Manual changes (`set`/`swap`) can move individual weeks; `/oncall` shows the real schedule._",
  ].join("\n");
}

function renderHistory(state: State, count: number, tz: string): string {
  if (state.history.length === 0) return "No changes yet.";
  const entries = state.history.slice(-count).reverse();
  const blocks = entries.map((e) => {
    const shown = e.changes.slice(0, 3).map((c) => `      ${describeChange(c)}`);
    if (e.changes.length > 3) shown.push(`      ...and ${e.changes.length - 3} more weeks`);
    return [`- ${formatTimestamp(e.at, tz)} - <@${e.by}> - ${e.summary}  \`${e.command}\``, ...shown].join("\n");
  });
  return [`*Last ${entries.length} change${entries.length === 1 ? "" : "s"}* (newest first)`, ...blocks].join("\n");
}

function requireAdmin(ctx: CommandContext): void {
  if (!ctx.isAdmin) {
    const who = ctx.adminIds.map((id) => `<@${id}>`).join(", ") || "the schedule admins";
    throw new UserError(`Only ${who} can change the on-call schedule. Ask them, or use \`/oncall\` to view it.`);
  }
}

/** Saves `next` as a new state with a history entry, if it changes who is on call. */
function commit(state: State, next: Rotation, ctx: CommandContext, command: string, summary: string): CommandResult {
  const thisWeek = mondayOf(ctx.today);
  const pruned = pruneOverrides(next, thisWeek);
  const changes = diffSchedules(state, pruned, thisWeek);
  if (changes.length === 0) {
    return { reply: `Nothing to change: that doesn't move anyone on any upcoming week.` };
  }
  const entry: HistoryEntry = {
    at: ctx.now.toISOString(),
    by: ctx.userId,
    command,
    summary,
    changes,
    before: rotationOf(state),
  };
  const newState: State = { ...rotationOf(pruned), history: [...state.history, entry].slice(-MAX_HISTORY) };
  const shown = changes.slice(0, 8).map((c) => `- ${describeChange(c, thisWeek)}`);
  if (changes.length > 8) shown.push(`- ...and ${changes.length - 8} more weeks`);
  return {
    reply: [`:white_check_mark: ${summary}`, ...shown, "_Announced in #tech-support. `/oncall undo` reverts it._"].join("\n"),
    state: newState,
    entry,
  };
}

export async function runCommand(text: string, state: State, ctx: CommandContext): Promise<CommandResult> {
  const tokens = tokenize(text);
  const command = `/oncall ${text.trim()}`.trim();
  const sub = (tokens[0] ?? "").toLowerCase();
  const args = tokens.slice(1);
  const thisWeek = mondayOf(ctx.today);

  if (sub === "" || sub === "schedule" || sub === "list" || sub === "show") {
    return { reply: renderSchedule(state, ctx.today, parseCount(args[0], DEFAULT_SCHEDULE_WEEKS, MAX_SCHEDULE_WEEKS)) };
  }
  if (/^\d+$/.test(sub)) {
    return { reply: renderSchedule(state, ctx.today, parseCount(sub, DEFAULT_SCHEDULE_WEEKS, MAX_SCHEDULE_WEEKS)) };
  }
  if (sub === "help") return { reply: HELP };
  if (sub === "history" || sub === "log") {
    return { reply: renderHistory(state, parseCount(args[0], DEFAULT_HISTORY, MAX_HISTORY), ctx.tz) };
  }
  if (sub === "team" && args.length === 0) return { reply: renderTeam(state, ctx.today) };

  switch (sub) {
    case "set":
    case "cover": {
      requireAdmin(ctx);
      if (args.length !== 2) throw new UserError("Usage: `/oncall set <week> <person>`, e.g. `/oncall set next ahmad`.");
      const week = parseUpcomingWeek(args[0], ctx.today);
      const person = await resolvePerson(args[1], state, ctx);
      const current = assignment(state, week).person;
      if (samePerson(current, person)) {
        return { reply: `${person.name} is already on call ${weekLabel(week, thisWeek)}.` };
      }
      return commit(
        state,
        putOnWeek(state, week, person),
        ctx,
        command,
        `${person.name} covers ${formatWeek(week)} (was ${nameOf(current)}).`,
      );
    }

    case "swap": {
      requireAdmin(ctx);
      if (args.length !== 2) throw new UserError("Usage: `/oncall swap <week> <week>`, e.g. `/oncall swap next +2`.");
      const a = parseUpcomingWeek(args[0], ctx.today);
      const b = parseUpcomingWeek(args[1], ctx.today);
      const pa = assignment(state, a).person;
      const pb = assignment(state, b).person;
      if (a === b || samePerson(pa, pb)) return { reply: "Those weeks already have the same person, nothing to swap." };
      if (!pa || !pb) throw new UserError("One of those weeks has nobody on call to swap.");
      return commit(
        state,
        putOnWeek(putOnWeek(state, a, pb), b, pa),
        ctx,
        command,
        `Swapped ${formatWeek(a)} (${pa.name}) with ${formatWeek(b)} (${pb.name}).`,
      );
    }

    case "clear":
    case "reset": {
      requireAdmin(ctx);
      if (args.length !== 1) throw new UserError("Usage: `/oncall clear <week>`.");
      const week = parseUpcomingWeek(args[0], ctx.today);
      if (!state.overrides[toISODate(week)]) {
        return { reply: `${formatWeek(week)} has no manual change; it already follows the rotation.` };
      }
      const overrides = { ...state.overrides };
      delete overrides[toISODate(week)];
      return commit(
        state,
        { ...state, overrides },
        ctx,
        command,
        `${formatWeek(week)} is back on the normal rotation.`,
      );
    }

    case "team": {
      requireAdmin(ctx);
      const action = (args[0] ?? "").toLowerCase();
      const { rest, from } = splitFrom(args.slice(1), ctx.today);
      const starting = from === thisWeek + 7 ? "from next week" : `from ${formatWeek(from)}`;

      if (action === "add") {
        if (rest.length !== 1) throw new UserError("Usage: `/oncall team add <person> [from <week>]`.");
        const person = await resolvePerson(rest[0], state, ctx);
        if (state.team.some((p) => samePerson(p, person))) {
          return { reply: `${person.name} is already in the rotation.` };
        }
        return commit(
          state,
          changeMembers(state, [...state.team, person], from, thisWeek),
          ctx,
          command,
          `${person.name} joins the rotation ${starting}.`,
        );
      }

      if (action === "remove") {
        if (rest.length !== 1) throw new UserError("Usage: `/oncall team remove <person> [from <week>]`.");
        const person = await resolvePerson(rest[0], state, ctx);
        if (!state.team.some((p) => samePerson(p, person))) {
          return { reply: `${person.name} isn't in the rotation.` };
        }
        if (state.team.length === 1) throw new UserError("That would leave the rotation empty.");
        const remaining = state.team.filter((p) => !samePerson(p, person));
        return commit(
          state,
          changeMembers(state, remaining, from, thisWeek),
          ctx,
          command,
          `${person.name} leaves the rotation ${starting}.`,
        );
      }

      if (action === "order") {
        if (rest.length === 0) throw new UserError("Usage: `/oncall team order <person> <person> ... [from <week>]`.");
        const team: Person[] = [];
        for (const token of rest) {
          const person = await resolvePerson(token, state, ctx);
          if (team.some((p) => samePerson(p, person))) throw new UserError(`${person.name} is listed twice.`);
          team.push(person);
        }
        return commit(
          state,
          setRotation(state, team, from, thisWeek),
          ctx,
          command,
          `New rotation ${starting}: ${team.map((p) => p.name).join(", ")}.`,
        );
      }

      throw new UserError("Usage: `/oncall team`, or `/oncall team add|remove|order ...`. See `/oncall help`.");
    }

    case "undo": {
      requireAdmin(ctx);
      const last = state.history.at(-1);
      if (!last) throw new UserError("Nothing to undo.");
      return commit(state, last.before, ctx, command, `Undid: ${last.summary}`);
    }

    default:
      throw new UserError(`Unknown command \`${tokens[0]}\`.\n\n${HELP}`);
  }
}
