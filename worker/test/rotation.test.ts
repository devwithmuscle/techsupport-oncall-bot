import { describe, expect, it } from "vitest";
import { formatWeek, mondayOf, parseISODate, todayIn, weekMarker, weekday } from "../src/dates";
import {
  type Rotation,
  SEED,
  assignment,
  changeMembers,
  diffSchedules,
  pruneOverrides,
  scheduleFrom,
  setRotation,
} from "../src/rotation";

const d = parseISODate;
const nameOn = (rot: Rotation, iso: string) => assignment(rot, d(iso)).person?.name;
const RALPH = SEED.team[0];
const HUSSEIN = SEED.team[1];
const AHMAD = SEED.team[2];

describe("dates", () => {
  it("knows Mondays", () => {
    expect(weekday(d("2026-12-14"))).toBe(0);
    expect(weekday(d("2026-12-20"))).toBe(6);
    expect(mondayOf(d("2026-12-20"))).toBe(d("2026-12-14"));
    expect(mondayOf(d("2026-12-14"))).toBe(d("2026-12-14"));
  });

  it("rejects impossible dates", () => {
    expect(() => d("2026-02-30")).toThrow();
    expect(() => d("26-12-14")).toThrow();
  });

  it("uses the local date, not UTC", () => {
    // 23:30 UTC Sunday is already Monday 01:30 in Beirut (winter, UTC+2).
    expect(todayIn("Asia/Beirut", new Date("2026-12-13T23:30:00Z"))).toBe(d("2026-12-14"));
  });

  it("builds the same week markers as Python's isocalendar()", () => {
    expect(weekMarker(d("2026-08-24"))).toBe("Week 35-2026");
    expect(weekMarker(d("2026-10-12"))).toBe("Week 42-2026");
    expect(weekMarker(d("2026-12-14"))).toBe("Week 51-2026");
    expect(weekMarker(d("2026-12-28"))).toBe("Week 53-2026");
    expect(weekMarker(d("2027-01-04"))).toBe("Week 1-2027");
    expect(weekMarker(d("2024-12-30"))).toBe("Week 1-2025");
  });

  it("formats weeks", () => {
    expect(formatWeek(d("2026-12-21"))).toBe("Mon Dec 21 - Sun Dec 27");
  });
});

describe("rotation", () => {
  it("seeds the live schedule from oncall_config.py (2026-09-28 anchor)", () => {
    expect(nameOn(SEED, "2026-09-28")).toBe("Ralph Rizk");
    expect(nameOn(SEED, "2026-10-05")).toBe("Hussein Yassine");
    expect(nameOn(SEED, "2026-10-12")).toBe("Ahmad Abdel Sater");
    expect(nameOn(SEED, "2026-10-19")).toBe("Ralph Rizk");
    expect(nameOn(SEED, "2026-11-02")).toBe("Ahmad Abdel Sater");
    expect(nameOn(SEED, "2026-12-14")).toBe("Ahmad Abdel Sater");
    expect(nameOn(SEED, "2026-12-21")).toBe("Ralph Rizk");
    // Before the anchor too (negative offsets).
    expect(nameOn(SEED, "2026-09-21")).toBe("Ahmad Abdel Sater");
  });

  it("any day in a week resolves to that week", () => {
    expect(nameOn(SEED, "2026-12-17")).toBe("Ahmad Abdel Sater");
    expect(assignment(SEED, d("2026-12-17")).week).toBe(d("2026-12-14"));
  });

  it("lets overrides win", () => {
    const rot = { ...SEED, overrides: { "2026-12-21": HUSSEIN } };
    expect(assignment(rot, d("2026-12-21"))).toMatchObject({ person: HUSSEIN, source: "override" });
    expect(scheduleFrom(rot, d("2026-12-15"), 3).map((a) => a.person?.name)).toEqual([
      "Ahmad Abdel Sater",
      "Hussein Yassine",
      "Hussein Yassine",
    ]);
  });

  it("diffs only weeks that changed, from the given week on", () => {
    const after = { ...SEED, overrides: { "2026-12-21": HUSSEIN, "2026-12-07": RALPH } };
    expect(diffSchedules(SEED, after, d("2026-12-14"))).toEqual([
      { week: "2026-12-21", from: RALPH, to: HUSSEIN },
    ]);
  });

  it("prunes overrides more than 12 weeks old", () => {
    const rot = { ...SEED, overrides: { "2026-01-05": RALPH, "2026-12-21": HUSSEIN } };
    expect(Object.keys(pruneOverrides(rot, d("2026-12-14")).overrides)).toEqual(["2026-12-21"]);
  });

  it("a new order from next week never moves this week", () => {
    const thisWeek = d("2026-12-14");
    // Plain rotation from Dec 21 would put Ralph (the last in this order) on Dec 14.
    const next = setRotation(SEED, [HUSSEIN, AHMAD, RALPH], thisWeek + 7, thisWeek);
    expect(nameOn(next, "2026-12-14")).toBe("Ahmad Abdel Sater"); // pinned
    expect(next.overrides["2026-12-14"]).toEqual(AHMAD);
    expect(nameOn(next, "2026-12-21")).toBe("Hussein Yassine");
    expect(nameOn(next, "2026-12-28")).toBe("Ahmad Abdel Sater");
    expect(nameOn(next, "2027-01-04")).toBe("Ralph Rizk");
  });

  it("removing next week's person hands the week to whoever was after them", () => {
    const thisWeek = d("2026-12-14");
    const next = changeMembers(SEED, [HUSSEIN, AHMAD], thisWeek + 7, thisWeek);
    expect(nameOn(next, "2026-12-14")).toBe("Ahmad Abdel Sater");
    expect(nameOn(next, "2026-12-21")).toBe("Hussein Yassine");
    expect(nameOn(next, "2026-12-28")).toBe("Ahmad Abdel Sater");
  });

  it("adding someone keeps the cycle going and puts them last", () => {
    const thisWeek = d("2026-12-14");
    const newcomer = { name: "Nour Haddad", slack_user_id: "U0NEW" };
    const next = changeMembers(SEED, [...SEED.team, newcomer], thisWeek + 7, thisWeek);
    expect(scheduleFrom(next, thisWeek, 6).map((a) => a.person?.name)).toEqual([
      "Ahmad Abdel Sater",
      "Ralph Rizk",
      "Hussein Yassine",
      "Ahmad Abdel Sater",
      "Nour Haddad",
      "Ralph Rizk",
    ]);
  });
});
