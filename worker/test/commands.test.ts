import { describe, expect, it } from "vitest";
import { type CommandContext, UserError, parseWeek, runCommand, tokenize } from "../src/commands";
import { parseISODate } from "../src/dates";
import { type State, SEED, assignment, rotationOf } from "../src/rotation";

const d = parseISODate;
const ADMIN = "U09G7RFKQDN";
const OUTSIDER = { name: "Nour Haddad", slack_user_id: "U0OUTSIDE" };

function fresh(): State {
  return { ...rotationOf(SEED), history: [] };
}

function ctx(overrides: Partial<CommandContext> = {}): CommandContext {
  return {
    userId: ADMIN,
    isAdmin: true,
    adminIds: [ADMIN],
    now: new Date("2026-12-15T07:00:00Z"),
    today: d("2026-12-15"), // Tuesday; this week = Mon Dec 14 (Ahmad), next = Dec 21 (Ralph)
    tz: "Asia/Beirut",
    lookupUser: async (id) => {
      if (id === OUTSIDER.slack_user_id) return OUTSIDER;
      throw new Error(`unknown user ${id}`);
    },
    ...overrides,
  };
}

const who = (state: State, iso: string) => assignment(state, d(iso)).person?.name;

async function run(text: string, state = fresh(), c = ctx()) {
  return runCommand(text, state, c);
}

describe("parsing", () => {
  it("keeps mentions whole", () => {
    expect(tokenize("set next <@U123|ralph.rizk>")).toEqual(["set", "next", "<@U123|ralph.rizk>"]);
  });

  it.each([
    ["this", "2026-12-14"],
    ["next", "2026-12-21"],
    ["+2", "2026-12-28"],
    ["2026-12-30", "2026-12-28"],
    ["22-dec", "2026-12-21"],
    ["dec-22", "2026-12-21"],
    ["22dec", "2026-12-21"],
    ["14-dec", "2026-12-14"], // this week still counts
    ["5-jan", "2027-01-04"], // no year: the next one
    ["1-dec", "2027-11-29"], // already past this year -> next year
  ])("week %s -> %s", (token, monday) => {
    expect(parseWeek(token, d("2026-12-15"))).toBe(d(monday));
  });

  it("rejects nonsense weeks", () => {
    expect(() => parseWeek("someday", d("2026-12-15"))).toThrow(UserError);
    expect(() => parseWeek("31-feb", d("2026-12-15"))).toThrow(UserError);
  });
});

describe("viewing (anyone)", () => {
  const viewer = ctx({ userId: "U0RANDOM", isAdmin: false });

  it("shows the next 8 weeks by default", async () => {
    const { reply, state } = await run("", fresh(), viewer);
    expect(state).toBeUndefined();
    expect(reply).toContain("*This week* (Mon Dec 14 - Sun Dec 20): Ahmad Abdel Sater");
    expect(reply).toContain("*Next week* (Mon Dec 21 - Sun Dec 27): Ralph Rizk");
    expect(reply.split("\n").filter((l) => l.startsWith("- "))).toHaveLength(8);
  });

  it("shows more weeks on request, capped", async () => {
    expect((await run("12", fresh(), viewer)).reply.split("\n").filter((l) => l.startsWith("- "))).toHaveLength(12);
    expect((await run("schedule 99", fresh(), viewer)).reply.split("\n").filter((l) => l.startsWith("- "))).toHaveLength(26);
  });

  it("shows the team with each person's next turn", async () => {
    const { reply } = await run("team", fresh(), viewer);
    expect(reply).toContain("1. Ralph Rizk - next rotation week Mon Dec 21 - Sun Dec 27");
    expect(reply).toContain("3. Ahmad Abdel Sater - next rotation week Mon Dec 14 - Sun Dec 20");
  });

  it("refuses changes from non-admins and names the admin", async () => {
    await expect(run("set next ahmad", fresh(), viewer)).rejects.toThrow(`Only <@${ADMIN}> can change`);
    await expect(run("undo", fresh(), viewer)).rejects.toThrow(UserError);
    await expect(run("team add ahmad", fresh(), viewer)).rejects.toThrow(UserError);
  });

  it("answers help and unknown commands", async () => {
    expect((await run("help")).reply).toContain("/oncall swap");
    await expect(run("dance")).rejects.toThrow("Unknown command");
  });
});

describe("set", () => {
  it("puts a team member on a week by first name and records history", async () => {
    const { state, entry, reply } = await run("set next hussein");
    expect(who(state!, "2026-12-21")).toBe("Hussein Yassine");
    expect(who(state!, "2026-12-28")).toBe("Hussein Yassine"); // his normal week is untouched
    expect(entry).toMatchObject({
      by: ADMIN,
      command: "/oncall set next hussein",
      changes: [{ week: "2026-12-21", from: SEED.team[0], to: SEED.team[1] }],
    });
    expect(state!.history).toHaveLength(1);
    expect(reply).toContain("Hussein Yassine covers Mon Dec 21 - Sun Dec 27 (was Ralph Rizk)");
  });

  it("accepts an @mention of someone outside the team", async () => {
    const { state } = await run("set this <@U0OUTSIDE|nour>");
    expect(who(state!, "2026-12-14")).toBe("Nour Haddad");
  });

  it("is a no-op when that person is already on", async () => {
    const result = await run("set next ralph");
    expect(result.state).toBeUndefined();
    expect(result.reply).toContain("already on call");
  });

  it("removes the override when set back to the rotation's person", async () => {
    const first = await run("set next hussein");
    const second = await run("set next ralph", first.state!);
    expect(second.state!.overrides).toEqual({});
  });

  it("refuses past and far-future weeks and unknown people", async () => {
    await expect(run("set 2026-12-01 ahmad")).rejects.toThrow("in the past");
    await expect(run("set +60 ahmad")).rejects.toThrow("more than a year away");
    await expect(run("set next zed")).rejects.toThrow("I don't know `zed`");
  });
});

describe("swap and clear", () => {
  it("swaps two weeks", async () => {
    const { state, entry } = await run("swap this next");
    expect(who(state!, "2026-12-14")).toBe("Ralph Rizk");
    expect(who(state!, "2026-12-21")).toBe("Ahmad Abdel Sater");
    expect(entry!.changes).toHaveLength(2);
  });

  it("clears a manual change", async () => {
    const swapped = await run("swap this next");
    const cleared = await run("clear next", swapped.state!);
    expect(who(cleared.state!, "2026-12-21")).toBe("Ralph Rizk");
    expect(who(cleared.state!, "2026-12-14")).toBe("Ralph Rizk"); // the other half stays
    expect((await run("clear +3")).reply).toContain("no manual change");
  });
});

describe("team changes", () => {
  it("reorders from next week, keeping this week", async () => {
    const { state } = await run("team order hussein ahmad ralph");
    expect(who(state!, "2026-12-14")).toBe("Ahmad Abdel Sater");
    expect(who(state!, "2026-12-21")).toBe("Hussein Yassine");
    expect(who(state!, "2026-12-28")).toBe("Ahmad Abdel Sater");
    expect(who(state!, "2027-01-04")).toBe("Ralph Rizk");
  });

  it("reorders from a later week", async () => {
    const { state } = await run("team order hussein ralph ahmad from 4-jan");
    expect(who(state!, "2026-12-21")).toBe("Ralph Rizk"); // pinned
    expect(who(state!, "2026-12-28")).toBe("Hussein Yassine"); // pinned (already him)
    expect(who(state!, "2027-01-04")).toBe("Hussein Yassine");
    expect(who(state!, "2027-01-11")).toBe("Ralph Rizk");
  });

  it("adds and removes people", async () => {
    const added = await run("team add <@U0OUTSIDE|nour>");
    expect(added.state!.team.map((p) => p.name)).toContain("Nour Haddad");
    const removed = await run("team remove ralph", added.state!);
    expect(removed.state!.team.map((p) => p.name)).not.toContain("Ralph Rizk");
    expect(who(removed.state!, "2026-12-14")).toBe("Ahmad Abdel Sater");
    // Once gone from the team (and never covering a week) the name no longer resolves.
    await expect(run("team remove ralph", removed.state!)).rejects.toThrow("I don't know `ralph`");
    // Known from covering a week, but not in the rotation.
    const covering = await run("set +2 <@U0OUTSIDE|nour>");
    expect((await run("team remove nour", covering.state!)).reply).toContain("isn't in the rotation");
  });

  it("rejects duplicates and an empty rotation", async () => {
    await expect(run("team order ralph ralph")).rejects.toThrow("listed twice");
    const one = await run("team order ralph from this");
    await expect(run("team remove ralph", one.state!)).rejects.toThrow("empty");
  });
});

describe("undo and history", () => {
  it("undo restores the previous schedule and is itself recorded", async () => {
    const changed = await run("set next hussein");
    const undone = await run("undo", changed.state!);
    expect(who(undone.state!, "2026-12-21")).toBe("Ralph Rizk");
    expect(undone.state!.history.map((h) => h.command)).toEqual(["/oncall set next hussein", "/oncall undo"]);
    expect(undone.entry!.summary).toContain("Undid: Hussein Yassine covers");
    await expect(run("undo")).rejects.toThrow("Nothing to undo");
  });

  it("lists changes newest first", async () => {
    const a = await run("set next hussein");
    const b = await run("swap +2 +3", a.state!);
    const { reply } = await run("history", b.state!, ctx({ isAdmin: false, userId: "U0RANDOM" }));
    const swapAt = reply.indexOf("/oncall swap +2 +3");
    const setAt = reply.indexOf("/oncall set next hussein");
    expect(swapAt).toBeGreaterThan(-1);
    expect(setAt).toBeGreaterThan(swapAt);
    expect(reply).toContain(`<@${ADMIN}>`);
    expect(reply).toContain("Ralph Rizk → *Hussein Yassine*");
  });
});
