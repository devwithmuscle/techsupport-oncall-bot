/**
 * techsupport-oncall Worker.
 *
 *   POST /slack/command   the /oncall slash command (Slack-signed)
 *   GET  /api/schedule    who is on call, for the GitHub Actions scripts (bearer token)
 *   GET  /health
 *
 *   cron                  backup trigger + watchdog for the weekly messages (scheduled.ts)
 *
 * The schedule lives in KV under one key, so every change (rotation,
 * overrides and the history entry together) is a single write.
 */
import { CommandContext, UserError, runCommand } from "./commands";
import { formatWeek, mondayOf, parseISODate, toISODate, todayIn } from "./dates";
import { announceChange } from "./effects";
import { scheduleFrom } from "./rotation";
import { runScheduled } from "./scheduled";
import { SlackClient, safeEqual, verifySlackSignature } from "./slack";
import { loadState, saveState } from "./store";

export { loadState, saveState };

export interface Env {
  ONCALL: KVNamespace;
  SLACK_SIGNING_SECRET: string;
  SLACK_BOT_TOKEN: string;
  ONCALL_API_TOKEN: string;
  /** Comma-separated Slack user IDs allowed to change the schedule. */
  ADMIN_USER_IDS: string;
  /** Where changes are announced, "#tech-support" or a channel ID. */
  CHANNEL: string;
  LOCAL_TZ: string;
  /** owner/repo whose workflows the cron trigger dispatches. */
  GITHUB_REPO: string;
  /** Fine-grained PAT, Actions: read & write on GITHUB_REPO. Optional: without it only the watchdog runs. */
  GITHUB_DISPATCH_TOKEN?: string;
}

const MAX_API_WEEKS = 52;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function adminIds(env: Env): string[] {
  return (env.ADMIN_USER_IDS ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

async function handleSlashCommand(request: Request, env: Env, ctx: ExecutionContext, now: Date): Promise<Response> {
  const body = await request.text();
  const ok = await verifySlackSignature(
    env.SLACK_SIGNING_SECRET,
    request.headers.get("X-Slack-Request-Timestamp"),
    request.headers.get("X-Slack-Signature"),
    body,
    Math.floor(now.getTime() / 1000),
  );
  if (!ok) return new Response("invalid signature", { status: 401 });

  const params = new URLSearchParams(body);
  const userId = params.get("user_id") ?? "";
  const text = params.get("text") ?? "";
  const responseUrl = params.get("response_url");
  const slack = new SlackClient(env.SLACK_BOT_TOKEN);
  const admins = adminIds(env);
  const commandCtx: CommandContext = {
    userId,
    isAdmin: admins.includes(userId),
    adminIds: admins,
    now,
    today: todayIn(env.LOCAL_TZ, now),
    tz: env.LOCAL_TZ,
    lookupUser: (id) => slack.lookupUser(id),
  };

  let reply: string;
  try {
    const state = await loadState(env.ONCALL);
    const result = await runCommand(text, state, commandCtx);
    reply = result.reply;
    if (result.state && result.entry) {
      await saveState(env.ONCALL, result.state);
      const entry = result.entry;
      // Slack wants an answer within 3 seconds; the announcement and DMs
      // run after we reply, and report back through response_url if any fail.
      ctx.waitUntil(
        (async () => {
          const errors = await announceChange(slack, env.CHANNEL, entry, commandCtx.today);
          if (errors.length && responseUrl) {
            await fetch(responseUrl, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                response_type: "ephemeral",
                text: `:warning: The change is saved, but some notifications failed:\n- ${errors.join("\n- ")}`,
              }),
            });
          }
          if (errors.length) console.error("announce errors", errors);
        })(),
      );
    }
  } catch (e) {
    if (e instanceof UserError) {
      reply = `:warning: ${e.message}`;
    } else {
      console.error("command failed", e);
      reply = `:x: Something went wrong, nothing was changed: ${e instanceof Error ? e.message : String(e)}`;
    }
  }
  return json({ response_type: "ephemeral", text: reply });
}

async function handleSchedule(request: Request, env: Env, now: Date): Promise<Response> {
  const auth = request.headers.get("Authorization") ?? "";
  if (!env.ONCALL_API_TOKEN || !safeEqual(auth, `Bearer ${env.ONCALL_API_TOKEN}`)) {
    return json({ error: "unauthorized" }, 401);
  }
  const url = new URL(request.url);
  let from = mondayOf(todayIn(env.LOCAL_TZ, now));
  const fromParam = url.searchParams.get("from");
  if (fromParam) {
    try {
      from = mondayOf(parseISODate(fromParam));
    } catch {
      return json({ error: "from must be YYYY-MM-DD" }, 400);
    }
  }
  const weeksParam = url.searchParams.get("weeks") ?? "2";
  if (!/^\d+$/.test(weeksParam) || Number(weeksParam) < 1 || Number(weeksParam) > MAX_API_WEEKS) {
    return json({ error: `weeks must be 1-${MAX_API_WEEKS}` }, 400);
  }
  const state = await loadState(env.ONCALL);
  const weeks = scheduleFrom(state, from, Number(weeksParam)).map((a) => ({
    week_start: toISODate(a.week),
    week_end: toISODate(a.week + 6),
    label: formatWeek(a.week),
    name: a.person?.name ?? null,
    slack_user_id: a.person?.slack_user_id ?? null,
    source: a.source,
  }));
  return json({ timezone: env.LOCAL_TZ, weeks });
}

export async function handle(request: Request, env: Env, ctx: ExecutionContext, now = new Date()): Promise<Response> {
  const { pathname } = new URL(request.url);
  if (request.method === "POST" && pathname === "/slack/command") return handleSlashCommand(request, env, ctx, now);
  if (request.method === "GET" && pathname === "/api/schedule") return handleSchedule(request, env, now);
  if (request.method === "GET" && pathname === "/health") return new Response("ok");
  return new Response("not found", { status: 404 });
}

export default {
  fetch: (request: Request, env: Env, ctx: ExecutionContext) => handle(request, env, ctx),
  scheduled: (controller: ScheduledController, env: Env, ctx: ExecutionContext) => {
    ctx.waitUntil(runScheduled(env, new Date(controller.scheduledTime)));
  },
} satisfies ExportedHandler<Env>;
