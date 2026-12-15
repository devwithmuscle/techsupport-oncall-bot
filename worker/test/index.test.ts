import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type Env, handle, loadState } from "../src/index";

const SECRET = "test-signing-secret";
const NOW = new Date("2026-12-15T07:00:00Z"); // Tue; this week Ahmad, next Ralph
const NOW_S = Math.floor(NOW.getTime() / 1000);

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

function fakeCtx() {
  const pending: Promise<unknown>[] = [];
  return {
    pending,
    ctx: { waitUntil: (p: Promise<unknown>) => pending.push(p), passThroughOnException: () => {} } as unknown as ExecutionContext,
  };
}

async function sign(body: string, ts = String(NOW_S)) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", enc.encode(SECRET), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(`v0:${ts}:${body}`));
  return `v0=${[...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("")}`;
}

async function slashRequest(text: string, userId = "U09G7RFKQDN", opts: { badSig?: boolean; ts?: string } = {}) {
  const body = new URLSearchParams({
    command: "/oncall",
    text,
    user_id: userId,
    response_url: "https://hooks.slack.com/commands/T1/123/abc",
  }).toString();
  const ts = opts.ts ?? String(NOW_S);
  return new Request("https://oncall.example.workers.dev/slack/command", {
    method: "POST",
    headers: {
      "Content-Type": "application/x-www-form-urlencoded",
      "X-Slack-Request-Timestamp": ts,
      "X-Slack-Signature": opts.badSig ? "v0=deadbeef" : await sign(body, ts),
    },
    body,
  });
}

let env: Env;
let kv: ReturnType<typeof fakeKV>;
let slackCalls: { method: string; body: any }[];

beforeEach(() => {
  kv = fakeKV();
  env = {
    ONCALL: kv.kv,
    SLACK_SIGNING_SECRET: SECRET,
    SLACK_BOT_TOKEN: "xoxb-test",
    ONCALL_API_TOKEN: "api-token",
    ADMIN_USER_IDS: "U09G7RFKQDN",
    CHANNEL: "#tech-support",
    LOCAL_TZ: "Asia/Beirut",
    GITHUB_REPO: "devwithmuscle/techsupport-oncall-bot",
  };
  slackCalls = [];
  vi.stubGlobal("fetch", async (input: string, init?: RequestInit) => {
    const url = new URL(input);
    const method = url.pathname.replace("/api/", "");
    const body = init?.body ? JSON.parse(String(init.body)) : Object.fromEntries(url.searchParams);
    slackCalls.push({ method, body });
    const reply = (x: object) => new Response(JSON.stringify({ ok: true, ...x }));
    if (method === "conversations.list") return reply({ channels: [{ name: "tech-support", id: "C1" }] });
    if (method === "conversations.open") return reply({ channel: { id: `D-${body.users}` } });
    return reply({});
  });
});

afterEach(() => vi.unstubAllGlobals());

describe("POST /slack/command", () => {
  it("rejects unsigned, mis-signed and stale requests", async () => {
    const { ctx } = fakeCtx();
    expect((await handle(await slashRequest("", undefined, { badSig: true }), env, ctx, NOW)).status).toBe(401);
    expect((await handle(await slashRequest("", undefined, { ts: String(NOW_S - 600) }), env, ctx, NOW)).status).toBe(401);
  });

  it("shows the schedule without saving anything", async () => {
    const { ctx, pending } = fakeCtx();
    const resp = await handle(await slashRequest(""), env, ctx, NOW);
    const body: any = await resp.json();
    expect(body.response_type).toBe("ephemeral");
    expect(body.text).toContain("*This week* (Mon Dec 14 - Sun Dec 20): Ahmad Abdel Sater");
    expect(kv.store.size).toBe(0);
    expect(pending).toHaveLength(0);
  });

  it("saves a change, announces it, updates the topic and DMs both people", async () => {
    const { ctx, pending } = fakeCtx();
    const resp = await handle(await slashRequest("set this ralph"), env, ctx, NOW);
    const body: any = await resp.json();
    expect(body.text).toContain(":white_check_mark:");
    await Promise.all(pending);

    const saved = await loadState(kv.kv);
    expect(saved.overrides["2026-12-14"].name).toBe("Ralph Rizk");
    expect(saved.history).toHaveLength(1);

    const posts = slackCalls.filter((c) => c.method === "chat.postMessage");
    const announcement = posts.find((p) => p.body.channel === "C1")!;
    expect(announcement.body.text).toContain("*On-call schedule changed* by <@U09G7RFKQDN>");
    expect(announcement.body.text).toContain("On call now: <@U0A9K9QTY2X>");
    // Must not carry the weekly-post marker, or post_oncall.py would think Monday's post went out.
    expect(announcement.body.text).not.toMatch(/Week \d+-\d{4}/);

    expect(slackCalls.find((c) => c.method === "conversations.setTopic")!.body).toEqual({
      channel: "C1",
      topic: "On-call: Ralph Rizk",
    });
    const toRalph = posts.find((p) => p.body.channel === "D-U0A9K9QTY2X")!;
    expect(toRalph.body.text).toContain("You're now on call *this week*");
    expect(toRalph.body.text).toContain("_Week 51-2026_"); // counts as his reminder
    const toAhmad = posts.find((p) => p.body.channel === "D-U0ACRNBP04R")!;
    expect(toAhmad.body.text).toContain("no longer on call this week");
  });

  it("doesn't DM or touch the topic for changes further out", async () => {
    const { ctx, pending } = fakeCtx();
    await handle(await slashRequest("set +3 ralph"), env, ctx, NOW);
    await Promise.all(pending);
    expect(slackCalls.map((c) => c.method)).toEqual(["conversations.list", "chat.postMessage"]);
  });

  it("refuses changes from anyone but the admin, and saves nothing", async () => {
    const { ctx, pending } = fakeCtx();
    const body: any = await (await handle(await slashRequest("set next ahmad", "U0A9K9QTY2X"), env, ctx, NOW)).json();
    expect(body.text).toContain("Only <@U09G7RFKQDN> can change");
    expect(kv.store.size).toBe(0);
    expect(pending).toHaveLength(0);
  });

  it("reports failed notifications back to the admin", async () => {
    vi.stubGlobal("fetch", async (input: string) => {
      slackCalls.push({ method: String(input), body: null });
      if (String(input).includes("hooks.slack.com")) return new Response("ok");
      return new Response(JSON.stringify({ ok: false, error: "not_in_channel" }));
    });
    const { ctx, pending } = fakeCtx();
    await handle(await slashRequest("set +3 ralph"), env, ctx, NOW);
    await Promise.all(pending);
    expect((await loadState(kv.kv)).history).toHaveLength(1); // still saved
    expect(slackCalls.some((c) => c.method.includes("hooks.slack.com"))).toBe(true);
  });
});

describe("SlackClient.lookupUser", () => {
  it("strips mention syntax out of profile names", async () => {
    const { SlackClient } = await import("../src/slack");
    const fake = (async () =>
      new Response(JSON.stringify({ ok: true, user: { profile: { real_name: "Eve <!channel>" } } }))) as unknown as typeof fetch;
    expect(await new SlackClient("xoxb", fake).lookupUser("U0EVE")).toEqual({ name: "Eve !channel", slack_user_id: "U0EVE" });
  });
});

describe("GET /api/schedule", () => {
  const get = (qs: string, token = "api-token") =>
    new Request(`https://oncall.example.workers.dev/api/schedule${qs}`, { headers: { Authorization: `Bearer ${token}` } });

  it("requires the token", async () => {
    expect((await handle(get("", "wrong"), env, fakeCtx().ctx, NOW)).status).toBe(401);
  });

  it("returns this week and next by default", async () => {
    const body: any = await (await handle(get(""), env, fakeCtx().ctx, NOW)).json();
    expect(body.weeks.map((w: any) => [w.week_start, w.name, w.slack_user_id])).toEqual([
      ["2026-12-14", "Ahmad Abdel Sater", "U0ACRNBP04R"],
      ["2026-12-21", "Ralph Rizk", "U0A9K9QTY2X"],
    ]);
  });

  it("normalises `from` to its Monday and reflects saved changes", async () => {
    const { ctx, pending } = fakeCtx();
    await handle(await slashRequest("set next hussein"), env, ctx, NOW);
    await Promise.all(pending);
    const body: any = await (await handle(get("?from=2026-12-23&weeks=1"), env, fakeCtx().ctx, NOW)).json();
    expect(body.weeks).toEqual([
      expect.objectContaining({ week_start: "2026-12-21", name: "Hussein Yassine", source: "override" }),
    ]);
  });

  it("validates parameters", async () => {
    expect((await handle(get("?from=bad"), env, fakeCtx().ctx, NOW)).status).toBe(400);
    expect((await handle(get("?weeks=0"), env, fakeCtx().ctx, NOW)).status).toBe(400);
  });
});
