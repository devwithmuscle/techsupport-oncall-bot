import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { localParts, parseISODate, zonedToUtcMs } from "../src/dates";
import type { Env } from "../src/index";
import { buildReminder, buildWeeklyPost, runScheduled } from "../src/scheduled";

const d = parseISODate;

function fakeKV() {
  const store = new Map<string, string>();
  return {
    store,
    kv: {
      get: async (key: string, type?: string) => {
        const v = store.get(key);
        if (v === undefined) return null;
        return type === "json" ? JSON.parse(v) : v;
      },
      put: async (key: string, value: string) => void store.set(key, value),
    } as unknown as KVNamespace,
  };
}

let env: Env;
let kv: ReturnType<typeof fakeKV>;
let calls: { url: string; method: string; body: any }[];
let history: { text: string }[];
let githubStatus: number;
let historyFails: boolean;

beforeEach(() => {
  kv = fakeKV();
  env = {
    ONCALL: kv.kv,
    SLACK_SIGNING_SECRET: "s",
    SLACK_BOT_TOKEN: "xoxb-test",
    ONCALL_API_TOKEN: "t",
    ADMIN_USER_IDS: "U09G7RFKQDN",
    CHANNEL: "#tech-support",
    LOCAL_TZ: "Asia/Beirut",
    GITHUB_REPO: "devwithmuscle/techsupport-oncall-bot",
    GITHUB_DISPATCH_TOKEN: "github_pat_test",
  };
  calls = [];
  history = [];
  githubStatus = 204;
  historyFails = false;
  vi.stubGlobal("fetch", async (input: string, init?: RequestInit) => {
    const url = new URL(input);
    const body = init?.body ? JSON.parse(String(init.body)) : Object.fromEntries(url.searchParams);
    if (url.hostname === "api.github.com") {
      calls.push({ url: url.pathname, method: "github", body });
      return new Response(githubStatus === 204 ? null : "Bad credentials", { status: githubStatus });
    }
    const method = url.pathname.replace("/api/", "");
    calls.push({ url: url.pathname, method, body });
    const ok = (x: object) => new Response(JSON.stringify({ ok: true, ...x }));
    if (method === "conversations.list") return ok({ channels: [{ name: "tech-support", id: "C1" }] });
    if (method === "conversations.open") return ok({ channel: { id: `D-${body.users}` } });
    if (method === "conversations.history") {
      if (historyFails) return new Response(JSON.stringify({ ok: false, error: "missing_scope" }));
      return ok({ messages: history });
    }
    return ok({});
  });
});

afterEach(() => vi.unstubAllGlobals());

const at = (iso: string) => runScheduled(env, new Date(iso));
const methods = () => calls.map((c) => c.method);
const posts = () => calls.filter((c) => c.method === "chat.postMessage");

describe("message formats match the Python scripts exactly", () => {
  it("weekly post", () => {
    expect(buildWeeklyPost(d("2026-12-14"), "U0ACRNBP04R", "Ralph Rizk")).toBe(
      ":calendar: *Tech Support On-Call Schedule*\nMonday, Dec 14 - Sunday, Dec 20\n\nThis week: <@U0ACRNBP04R>\nNext week: Ralph Rizk\n\n_Week 51-2026_",
    );
    // Zero-padded day, like strftime("%d").
    expect(buildWeeklyPost(d("2027-03-01"), "U09G7RFKQDN", "Ahmad Abdel Sater")).toBe(
      ":calendar: *Tech Support On-Call Schedule*\nMonday, Mar 01 - Sunday, Mar 07\n\nThis week: <@U09G7RFKQDN>\nNext week: Ahmad Abdel Sater\n\n_Week 9-2027_",
    );
  });

  it("reminder", () => {
    expect(buildReminder(d("2026-12-21"))).toBe(
      ":calendar: *Tech Support On-Call Schedule*\nMonday, Dec 21 - Sunday, Dec 27\n\nYou're on call starting Monday.\n\n_Week 52-2026_",
    );
  });
});

describe("local time", () => {
  it("handles Beirut winter and summer offsets", () => {
    expect(localParts("Asia/Beirut", new Date("2026-12-14T05:00:00Z"))).toEqual({ day: d("2026-12-14"), weekday: 0, hour: 7 });
    expect(localParts("Asia/Beirut", new Date("2027-06-07T04:00:00Z"))).toEqual({ day: d("2027-06-07"), weekday: 0, hour: 7 });
    expect(new Date(zonedToUtcMs(d("2026-12-14"), 7, "Asia/Beirut")).toISOString()).toBe("2026-12-14T05:00:00.000Z");
    expect(new Date(zonedToUtcMs(d("2027-06-07"), 7, "Asia/Beirut")).toISOString()).toBe("2027-06-07T04:00:00.000Z");
  });
});

describe("dispatch at the target hour", () => {
  it("Monday 07:00 Beirut (winter) dispatches oncall.yml with no inputs", async () => {
    await at("2026-12-14T05:00:00Z");
    expect(calls).toEqual([
      {
        url: "/repos/devwithmuscle/techsupport-oncall-bot/actions/workflows/oncall.yml/dispatches",
        method: "github",
        body: { ref: "main" },
      },
    ]);
  });

  it("Monday 07:00 Beirut (summer) is 04:00 UTC", async () => {
    await at("2027-06-07T04:00:00Z");
    expect(calls.map((c) => c.url)).toEqual([
      "/repos/devwithmuscle/techsupport-oncall-bot/actions/workflows/oncall.yml/dispatches",
    ]);
  });

  it("Friday 08:00 Beirut dispatches oncall-reminder.yml", async () => {
    await at("2026-12-18T06:00:00Z");
    expect(calls.map((c) => c.url)).toEqual([
      "/repos/devwithmuscle/techsupport-oncall-bot/actions/workflows/oncall-reminder.yml/dispatches",
    ]);
  });

  it("does nothing at other hours or on other days", async () => {
    await at("2026-12-14T04:00:00Z"); // Mon 06:00
    await at("2026-12-14T05:30:00Z"); // Mon 07:30: dispatch is only at :00
    await at("2026-12-14T06:30:00Z"); // Mon 08:30, before the watchdog window
    await at("2026-12-14T07:00:00Z"); // Mon 09:00: the watchdog runs at :30, away from GitHub's :00 runs
    await at("2026-12-14T19:30:00Z"); // Mon 21:30, after the window
    await at("2026-12-15T05:00:00Z"); // Tuesday
    expect(calls).toEqual([]);
  });

  it("without a dispatch token, skips dispatch quietly", async () => {
    delete env.GITHUB_DISPATCH_TOKEN;
    await at("2026-12-14T05:00:00Z");
    expect(calls).toEqual([]);
  });

  it("alerts the admin once a day when GitHub rejects the dispatch", async () => {
    githubStatus = 401;
    await at("2026-12-14T05:00:00Z");
    await at("2026-12-14T05:00:30Z"); // a retry the same day doesn't alert again
    const alerts = posts();
    expect(alerts).toHaveLength(1);
    expect(alerts[0].body.channel).toBe("D-U09G7RFKQDN");
    expect(alerts[0].body.text).toContain("HTTP 401");
    expect(alerts[0].body.text).toContain("GITHUB_DISPATCH_TOKEN");
  });
});

describe("watchdog: Monday post", () => {
  it("does nothing when the post already went out", async () => {
    history = [{ text: ":calendar: ...\n\n_Week 51-2026_" }];
    await at("2026-12-14T07:30:00Z"); // Mon 09:30
    expect(methods()).toEqual(["conversations.list", "conversations.history"]);
    // Only looks at messages since Monday 07:00 Beirut.
    expect(calls[1].body.oldest).toBe(String(Date.parse("2026-12-14T05:00:00Z") / 1000));
  });

  it("posts it, sets the topic and alerts the admin when it's missing", async () => {
    await at("2026-12-14T07:30:00Z");
    const [post, alert] = posts();
    expect(post.body).toMatchObject({
      channel: "C1",
      text: buildWeeklyPost(d("2026-12-14"), "U0ACRNBP04R", "Ralph Rizk"),
    });
    expect(calls.find((c) => c.method === "conversations.setTopic")!.body).toEqual({
      channel: "C1",
      topic: "On-call: Ahmad Abdel Sater",
    });
    expect(alert.body.channel).toBe("D-U09G7RFKQDN");
    expect(alert.body.text).toContain("hadn't gone out by 9:30");
    expect(alert.body.text).toContain("GitHub Actions and cron-job.org both missed it");
  });

  it("never posts when it can't read the channel history, and says so", async () => {
    historyFails = true;
    await at("2026-12-14T07:30:00Z");
    const sent = posts();
    expect(sent).toHaveLength(1);
    expect(sent[0].body.channel).toBe("D-U09G7RFKQDN");
    expect(sent[0].body.text).toContain("Nothing was posted");
  });

  it("says the 20:30 check was the last one of the day", async () => {
    historyFails = true;
    await at("2026-12-14T18:30:00Z"); // Mon 20:30 Beirut
    expect(posts()[0].body.text).toContain("That was the last check today");
  });

  it("keeps alerting on later runs if an alert couldn't be delivered", async () => {
    historyFails = true;
    const realFetch = globalThis.fetch;
    // Slack is down for DMs on the first run: the alert fails, so no once-a-day flag is set.
    vi.stubGlobal("fetch", async (input: string, init?: RequestInit) =>
      String(input).includes("conversations.open")
        ? new Response(JSON.stringify({ ok: false, error: "service_unavailable" }))
        : realFetch(input, init),
    );
    await at("2026-12-14T07:30:00Z");
    expect([...kv.store.keys()].filter((k) => k.startsWith("alert:"))).toEqual([]);
    vi.stubGlobal("fetch", realFetch);
    await at("2026-12-14T08:30:00Z");
    expect(posts().filter((p) => p.body.channel === "D-U09G7RFKQDN")).toHaveLength(1);
    expect([...kv.store.keys()].filter((k) => k.startsWith("alert:"))).toHaveLength(1);
  });

  it("still posts when nobody is on next week, and tells the admin the real reason", async () => {
    // /oncall never allows an empty team, so build the state directly: Ahmad covers this week, nobody next.
    await kv.kv.put(
      "state",
      JSON.stringify({
        team: [],
        rotation_start: "2026-09-28",
        overrides: { "2026-12-14": { name: "Ahmad Abdel Sater", slack_user_id: "U0ACRNBP04R" } },
        history: [],
      }),
    );
    await at("2026-12-14T07:30:00Z");
    const [post, alert] = posts();
    expect(post.body.text).toContain("Next week: nobody");
    expect(alert.body.text).toContain("Nobody is on call next week");
    expect(alert.body.text).not.toContain("both missed it");
  });
});

describe("watchdog: Friday reminder", () => {
  it("DMs next week's person when the reminder is missing", async () => {
    await at("2026-12-18T08:30:00Z"); // Fri 10:30; next week (Dec 21) is Ralph
    const dm = posts().find((p) => p.body.channel === "D-U0A9K9QTY2X")!;
    expect(dm.body.text).toBe(buildReminder(d("2026-12-21")));
    const history = calls.find((c) => c.method === "conversations.history")!;
    expect(history.body.oldest).toBe(String(Date.parse("2026-12-18T06:00:00Z") / 1000));
  });

  it("does nothing when the reminder (or an /oncall change DM) already carries the marker", async () => {
    history = [{ text: "You're on call starting Monday\n\n_Week 52-2026_" }];
    await at("2026-12-18T08:30:00Z");
    expect(posts()).toEqual([]);
  });
});
