/** KV persistence. The whole schedule is one JSON document, so every change is one write. */
import { type State, SEED, rotationOf } from "./rotation";

const STATE_KEY = "state";

export async function loadState(kv: KVNamespace): Promise<State> {
  const stored = await kv.get<State>(STATE_KEY, "json");
  return stored ?? { ...rotationOf(SEED), history: [] };
}

export async function saveState(kv: KVNamespace, state: State): Promise<void> {
  await kv.put(STATE_KEY, JSON.stringify(state));
}
