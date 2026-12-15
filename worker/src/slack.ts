/** Slack request verification and the few Web API calls the Worker needs. */
import type { Person } from "./rotation";

const encoder = new TextEncoder();

/** Constant-time string comparison. */
export function safeEqual(a: string, b: string): boolean {
  const x = encoder.encode(a);
  const y = encoder.encode(b);
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) diff |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return diff === 0;
}

async function hmacHex(secret: string, message: string): Promise<string> {
  const key = await crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, [
    "sign",
  ]);
  const sig = await crypto.subtle.sign("HMAC", key, encoder.encode(message));
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * Checks Slack's X-Slack-Signature over the raw body
 * (https://api.slack.com/authentication/verifying-requests-from-slack),
 * rejecting anything older than 5 minutes so a captured request can't be
 * replayed later.
 */
export async function verifySlackSignature(
  signingSecret: string,
  timestamp: string | null,
  signature: string | null,
  body: string,
  nowSeconds: number,
): Promise<boolean> {
  if (!signingSecret || !timestamp || !signature || !/^\d+$/.test(timestamp)) return false;
  if (Math.abs(nowSeconds - Number(timestamp)) > 300) return false;
  const expected = `v0=${await hmacHex(signingSecret, `v0:${timestamp}:${body}`)}`;
  return safeEqual(expected, signature);
}

export class SlackClient {
  constructor(
    private readonly token: string,
    private readonly fetchImpl: typeof fetch = fetch,
  ) {}

  private async check(method: string, resp: Response): Promise<any> {
    const result: any = await resp.json();
    if (!result.ok) {
      const scopes = result.needed ? ` (needed=${result.needed}, provided=${result.provided})` : "";
      throw new Error(`Slack ${method} failed: ${result.error}${scopes}`);
    }
    return result;
  }

  /** Write methods take JSON. */
  async post(method: string, payload: Record<string, unknown>): Promise<any> {
    const resp = await this.fetchImpl(`https://slack.com/api/${method}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${this.token}`, "Content-Type": "application/json; charset=utf-8" },
      body: JSON.stringify(payload),
    });
    return this.check(method, resp);
  }

  /** Read methods (users.info, conversations.list) don't accept JSON bodies; use query params. */
  async get(method: string, params: Record<string, string>): Promise<any> {
    const qs = new URLSearchParams(params).toString();
    const resp = await this.fetchImpl(`https://slack.com/api/${method}?${qs}`, {
      headers: { Authorization: `Bearer ${this.token}` },
    });
    return this.check(method, resp);
  }

  async postMessage(channel: string, text: string): Promise<void> {
    await this.post("chat.postMessage", { channel, text, unfurl_links: false });
  }

  async setTopic(channelId: string, topic: string): Promise<void> {
    await this.post("conversations.setTopic", { channel: channelId, topic });
  }

  async openDm(userId: string): Promise<string> {
    const result = await this.post("conversations.open", { users: userId });
    return result.channel.id;
  }

  async lookupUser(userId: string): Promise<Person> {
    const result = await this.get("users.info", { user: userId });
    const u = result.user;
    const raw: string = u.profile?.real_name || u.real_name || u.profile?.display_name || u.name || userId;
    // Names end up in channel messages; drop the characters Slack uses for
    // mentions and special pings (<!channel>), so a profile name can't inject one.
    const name = raw.replace(/[<>&]/g, "").trim() || userId;
    return { name, slack_user_id: userId };
  }

  /**
   * True if any message in `channel` since `oldestSeconds` contains `marker`.
   * Pages through everything in that window. Throws on any API error, so a
   * caller never treats "couldn't check" as "not posted".
   */
  async hasMessageSince(channel: string, marker: string, oldestSeconds: number): Promise<boolean> {
    let cursor = "";
    do {
      const params: Record<string, string> = { channel, limit: "200", oldest: String(oldestSeconds) };
      if (cursor) params.cursor = cursor;
      const result = await this.get("conversations.history", params);
      if ((result.messages ?? []).some((m: any) => String(m.text ?? "").includes(marker))) return true;
      cursor = result.response_metadata?.next_cursor ?? "";
    } while (cursor);
    return false;
  }

  /** "#tech-support" -> its ID. An ID (C.../G...) is returned as is. */
  async resolveChannelId(channel: string): Promise<string> {
    if (/^[CG][A-Z0-9]+$/.test(channel)) return channel;
    const target = channel.replace(/^#/, "");
    let cursor = "";
    do {
      const params: Record<string, string> = { types: "public_channel,private_channel", limit: "200" };
      if (cursor) params.cursor = cursor;
      const result = await this.get("conversations.list", params);
      const found = result.channels?.find((c: any) => c.name === target);
      if (found) return found.id;
      cursor = result.response_metadata?.next_cursor ?? "";
    } while (cursor);
    throw new Error(`Channel ${channel} not found (is the bot invited to it?)`);
  }
}
