/**
 * Calendar-date helpers. A `Day` is a whole number of days since 1970-01-01,
 * with no time zone, so week arithmetic is plain integer math and never
 * trips over DST or the Worker's UTC clock.
 */
export type Day = number;

const MS_PER_DAY = 86_400_000;

export function parseISODate(s: string): Day {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
  if (!m) throw new Error(`Not a YYYY-MM-DD date: ${s}`);
  const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
  return fromYMD(y, mo, d);
}

/** Day for a calendar date, or throws if it doesn't exist (e.g. Feb 30). */
export function fromYMD(y: number, month: number, d: number): Day {
  const ms = Date.UTC(y, month - 1, d);
  const back = new Date(ms);
  if (back.getUTCFullYear() !== y || back.getUTCMonth() !== month - 1 || back.getUTCDate() !== d) {
    throw new Error(`Not a real date: ${y}-${month}-${d}`);
  }
  return ms / MS_PER_DAY;
}

export function toISODate(day: Day): string {
  return new Date(day * MS_PER_DAY).toISOString().slice(0, 10);
}

export function yearOf(day: Day): number {
  return new Date(day * MS_PER_DAY).getUTCFullYear();
}

/** 0 = Monday ... 6 = Sunday (1970-01-01 was a Thursday). */
export function weekday(day: Day): number {
  return (((day + 3) % 7) + 7) % 7;
}

export function mondayOf(day: Day): Day {
  return day - weekday(day);
}

/** Today's calendar date in `tz` (e.g. "Asia/Beirut"). */
export function todayIn(tz: string, now: Date = new Date()): Day {
  const s = new Intl.DateTimeFormat("en-CA", {
    timeZone: tz,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(now);
  return parseISODate(s);
}

/** "Mon Dec 22" */
export function formatDay(day: Day): string {
  return new Date(day * MS_PER_DAY)
    .toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" })
    .replace(",", "");
}

/** "Mon Dec 22 - Sun Dec 28" */
export function formatWeek(monday: Day): string {
  return `${formatDay(monday)} - ${formatDay(monday + 6)}`;
}

/** "Dec 15 09:12" in `tz`, for the history list. */
export function formatTimestamp(iso: string, tz: string): string {
  return new Date(iso)
    .toLocaleString("en-US", {
      timeZone: tz,
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    })
    .replace(",", "");
}

/**
 * The de-dup marker the Python scripts embed in their posts, e.g.
 * "Week 52-2026" - ISO week number and ISO year, same as Python's
 * date.isocalendar(). Only put this in DMs to the incoming on-call person
 * (so the Friday reminder doesn't repeat what the Worker just told them),
 * never in #tech-support: a marker there would suppress the Monday post.
 */
export function weekMarker(monday: Day): string {
  const thursday = mondayOf(monday) + 3; // the ISO year is the year of the week's Thursday
  const isoYear = yearOf(thursday);
  const jan1 = fromYMD(isoYear, 1, 1);
  const week = Math.floor((thursday - jan1) / 7) + 1;
  return `Week ${week}-${isoYear}`;
}

/** "Monday, Dec 07" - same as Python's strftime("%A, %b %d"), used in the weekly post. */
export function formatLongDay(day: Day): string {
  const d = new Date(day * MS_PER_DAY);
  const weekdayName = d.toLocaleDateString("en-US", { weekday: "long", timeZone: "UTC" });
  const month = d.toLocaleDateString("en-US", { month: "short", timeZone: "UTC" });
  return `${weekdayName}, ${month} ${String(d.getUTCDate()).padStart(2, "0")}`;
}

/** Local calendar day, weekday (0 = Monday) and hour in `tz` at instant `now`. */
export function localParts(tz: string, now: Date): { day: Day; weekday: number; hour: number } {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", {
      timeZone: tz,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      hourCycle: "h23",
    })
      .formatToParts(now)
      .map((p) => [p.type, p.value]),
  );
  const day = fromYMD(Number(parts.year), Number(parts.month), Number(parts.day));
  return { day, weekday: weekday(day), hour: Number(parts.hour) };
}

/** Offset of `tz` from UTC at instant `ms`, in ms (e.g. +2h for Beirut in winter). */
function tzOffsetMs(tz: string, ms: number): number {
  const p = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", {
      timeZone: tz,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
    })
      .formatToParts(new Date(ms))
      .map((x) => [x.type, x.value]),
  );
  const asUtc = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second);
  return asUtc - ms;
}

/** The UTC instant (ms) of `hour`:00 local time on `day` in `tz`. */
export function zonedToUtcMs(day: Day, hour: number, tz: string): number {
  const guess = day * MS_PER_DAY + hour * 3_600_000;
  const first = guess - tzOffsetMs(tz, guess);
  return guess - tzOffsetMs(tz, first);
}
