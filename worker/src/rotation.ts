/**
 * The on-call rotation model. This Worker is the single source of truth for
 * who is on call: the GitHub Actions scripts ask it via /api/schedule, and
 * /oncall in Slack changes it. Nothing here talks to Slack or KV.
 */
import { type Day, mondayOf, parseISODate, toISODate } from "./dates";

export interface Person {
  name: string;
  slack_user_id: string;
}

export interface Rotation {
  /** Rotation order: team[0] is on call the week of rotation_start, then team[1], ... */
  team: Person[];
  /** A Monday, YYYY-MM-DD. */
  rotation_start: string;
  /** Monday (YYYY-MM-DD) -> who covers that week instead of the rotation. */
  overrides: Record<string, Person>;
}

export interface WeekChange {
  week: string;
  from: Person | null;
  to: Person | null;
}

export interface HistoryEntry {
  /** ISO timestamp. */
  at: string;
  /** Slack user ID of whoever ran the command. */
  by: string;
  /** The command as typed, e.g. "/oncall set next ahmad". */
  command: string;
  summary: string;
  /** Upcoming weeks whose on-call person changed. */
  changes: WeekChange[];
  /** The rotation before this change, so /oncall undo can restore it. */
  before: Rotation;
}

export interface State extends Rotation {
  history: HistoryEntry[];
}

export interface Assignment {
  week: Day;
  person: Person | null;
  source: "override" | "rotation" | "none";
}

/**
 * The rotation as it stood in oncall_config.py when the Worker took over
 * (2026-09-28 anchor: Ralph, Hussein, Ahmad). Used once, to seed KV when it
 * is empty; after that KV is the source of truth and this is never read.
 */
export const SEED: Rotation = {
  team: [
    { name: "Ralph Rizk", slack_user_id: "U0A9K9QTY2X" },
    { name: "Hussein Yassine", slack_user_id: "U09G7RFKQDN" },
    { name: "Ahmad Abdel Sater", slack_user_id: "U0ACRNBP04R" },
  ],
  rotation_start: "2026-09-28",
  overrides: {},
};

export const MAX_HISTORY = 100;
/** How far ahead a change is looked for, and announced. */
export const DIFF_HORIZON_WEEKS = 52;
/** Overrides for weeks older than this are dropped on save. */
const KEEP_PAST_OVERRIDE_WEEKS = 12;

function mod(a: number, n: number): number {
  return ((a % n) + n) % n;
}

export function rotationOf(state: Rotation): Rotation {
  return {
    team: state.team.map((p) => ({ ...p })),
    rotation_start: state.rotation_start,
    overrides: Object.fromEntries(Object.entries(state.overrides).map(([k, p]) => [k, { ...p }])),
  };
}

export function samePerson(a: Person | null, b: Person | null): boolean {
  return (a?.slack_user_id ?? null) === (b?.slack_user_id ?? null);
}

/** Who the plain rotation (ignoring overrides) puts on the week starting `week`. */
export function basePerson(rot: Rotation, week: Day): Person | null {
  if (rot.team.length === 0) return null;
  const weeks = Math.floor((mondayOf(week) - parseISODate(rot.rotation_start)) / 7);
  return rot.team[mod(weeks, rot.team.length)];
}

export function assignment(rot: Rotation, week: Day): Assignment {
  const monday = mondayOf(week);
  const override = rot.overrides[toISODate(monday)];
  if (override) return { week: monday, person: override, source: "override" };
  const person = basePerson(rot, monday);
  return { week: monday, person, source: person ? "rotation" : "none" };
}

export function scheduleFrom(rot: Rotation, from: Day, count: number): Assignment[] {
  const start = mondayOf(from);
  return Array.from({ length: count }, (_, i) => assignment(rot, start + 7 * i));
}

/** Weeks from `from` (inclusive) whose person differs between two rotations. */
export function diffSchedules(
  before: Rotation,
  after: Rotation,
  from: Day,
  horizonWeeks = DIFF_HORIZON_WEEKS,
): WeekChange[] {
  const changes: WeekChange[] = [];
  const start = mondayOf(from);
  for (let i = 0; i < horizonWeeks; i++) {
    const week = start + 7 * i;
    const a = assignment(before, week).person;
    const b = assignment(after, week).person;
    if (!samePerson(a, b)) changes.push({ week: toISODate(week), from: a, to: b });
  }
  return changes;
}

/** Drops overrides for weeks long past, so state doesn't grow forever. */
export function pruneOverrides(rot: Rotation, thisWeek: Day): Rotation {
  const cutoff = mondayOf(thisWeek) - 7 * KEEP_PAST_OVERRIDE_WEEKS;
  const overrides = Object.fromEntries(
    Object.entries(rot.overrides).filter(([week]) => parseISODate(week) >= cutoff),
  );
  return { ...rot, overrides };
}

/**
 * Replaces the rotation with `team` (in order), starting at `fromWeek`:
 * team[0] is on call that week, and it cycles from there. Every week from
 * `thisWeek` up to (not including) `fromWeek` keeps whoever was on it, by
 * pinning it as an override where needed - so "change the order from next
 * week" can never silently change who is on call right now.
 */
export function setRotation(rot: Rotation, team: Person[], fromWeek: Day, thisWeek: Day): Rotation {
  const next: Rotation = {
    team: team.map((p) => ({ ...p })),
    rotation_start: toISODate(mondayOf(fromWeek)),
    overrides: { ...rot.overrides },
  };
  for (let week = mondayOf(thisWeek); week < mondayOf(fromWeek); week += 7) {
    const was = assignment(rot, week).person;
    if (was && !samePerson(was, assignment(next, week).person)) {
      next.overrides[toISODate(week)] = { ...was };
    }
  }
  return next;
}

/**
 * New team membership, continuing the cycle where it is: whoever the
 * current rotation would put on `fromWeek` stays on it (or, if they are
 * leaving, the next remaining person in the current order does), and the
 * order carries on from them. A newcomer goes last in the cycle.
 */
export function changeMembers(rot: Rotation, members: Person[], fromWeek: Day, thisWeek: Day): Rotation {
  const ids = new Set(members.map((p) => p.slack_user_id));
  const kept = rot.team.filter((p) => ids.has(p.slack_user_id));
  const added = members.filter((p) => !rot.team.some((t) => t.slack_user_id === p.slack_user_id));

  let first: Person | undefined;
  const due = basePerson(rot, fromWeek);
  if (due) {
    const at = rot.team.findIndex((p) => p.slack_user_id === due.slack_user_id);
    for (let i = 0; i < rot.team.length && !first; i++) {
      const candidate = rot.team[(at + i) % rot.team.length];
      if (ids.has(candidate.slack_user_id)) first = candidate;
    }
  }
  const pivot = first ? kept.findIndex((p) => p.slack_user_id === first!.slack_user_id) : 0;
  const ordered = [...kept.slice(pivot), ...kept.slice(0, pivot), ...added];
  return setRotation(rot, ordered, fromWeek, thisWeek);
}
