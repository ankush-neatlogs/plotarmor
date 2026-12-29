// Reads back what a run did to the target system, and finds the call behind each effect.
//
// The rules are those of `plotarmor.runtime.effects`. When an answer is not certain, the tool is left
// out: that is missing evidence, and not "no effects".
import { canonical } from "./canonical.ts";
import type { Effect, EffectsBefore, EffectsRead, Payload, Request, RunContext } from "./contract.ts";
import { type Fields, has, isPlain, payload } from "./payload.ts";
import { isSecret } from "./secrets.ts";
import type { Definition, ReadBack, Tool } from "./tool.ts";

/** One call as it is on record. `through` is the tool that was really called. */
export type Made = {
  readonly tool: string;
  readonly through: Tool;
  readonly call_id: string;
  readonly action: Action | null;
  readonly idempotency_key: string | null;
  readonly started_ms: number;
  ended_ms: number | null;
  effect_id: string | null;
  /** False only if an error says for sure that nothing was written. */
  mayHaveWritten: boolean;
};

/** Which thing a write acts on, and what must stay the same in a repeat. */
type Action = { readonly key: string; readonly content: string; readonly identity: Fields };

/** What a run and the sub-agents that it started in this process did. */
export class Work {
  readonly calls: Made[] = [];
  readonly tools = new Map<string, Tool | null>(); // null: two tools have this name
  /** By tool, the ids of the effects that were there before its first call, and who read them. */
  readonly before = new Map<string, { readonly readBack: ReadBack; readonly ids: ReadonlySet<string> }>();
  /** The runs whose events a reader finds from the first one, and the number of the last event of each. */
  readonly logs: { readonly runId: string; readonly last: number }[] = [];
  readonly context: RunContext;

  constructor(context: RunContext) {
    this.context = context;
  }

  /**
   * What is on record now. The agent can go on while somebody reads: what it does then changes nothing
   * here, because the reading may have missed it.
   */
  now(): { readonly work: Work; readonly seen: Record<string, number> } {
    const work = new Work(this.context);
    work.calls.push(...this.calls.map((call) => ({ ...call })));
    for (const [name, tool] of this.tools) work.tools.set(name, tool);
    for (const [name, look] of this.before) work.before.set(name, look);
    const stored = this.logs.filter((log) => log.last > 0);
    return { work, seen: Object.fromEntries(stored.map((log) => [log.runId, log.last])) };
  }

  add(tool: Tool): void {
    const { name } = tool.definition;
    const known = this.tools.get(name);
    if (known === undefined) this.tools.set(name, tool);
    else if (known && canonical(known.definition) !== canonical(tool.definition)) this.tools.set(name, null);
  }
}

export function actionOf(context: RunContext, tool: Definition, sent: Payload): Action | null {
  if (!isPlain(sent.value)) return null;
  const named = [...tool.identity_fields, ...tool.content_fields];
  return named.every((name) => has(sent, name)) ? action(context, tool, sent.value) : null;
}

function action(context: RunContext, tool: Definition, fields: Readonly<Fields>): Action | null {
  const identity = pick(tool.identity_fields, fields);
  if (!tool.identity_fields.length || Object.values(identity).includes(null)) return null;
  const work = context.task_id != null ? `task:${context.task_id}` : `run:${context.root_run_id ?? context.run_id}`;
  return {
    key: canonical([work, tool.name, normal(identity)]),
    content: canonical(normal(pick(tool.content_fields, fields))),
    identity,
  };
}

/** One form for values that a repeat may write in another way, such as with spaces around them. */
function normal(value: unknown): unknown {
  if (typeof value === "string") return value.normalize("NFC").trim();
  if (Array.isArray(value)) return value.map(normal);
  return isPlain(value) ? Object.fromEntries(Object.entries(value).map(([name, item]) => [name, normal(item)])) : value;
}

function pick(names: readonly string[], fields: Readonly<Fields>): Fields {
  return Object.fromEntries(names.map((name) => [name, fields[name] ?? null]));
}

type Look = { readonly body: EffectsBefore; readonly readBack: ReadBack };

/** What the target system holds now for the things that were asked for. */
export async function readBefore(work: Work, limitMs: number): Promise<Look[]> {
  const read = [...work.tools.values()].map(async (tool): Promise<Look | null> => {
    const wanted = tool?.readBack ? requested(work, tool.definition).map((one) => one.identity) : [];
    if (!tool || !wanted.length) return null;
    const found = await find(tool, wanted, limitMs);
    const effects = found && [...found.values()].map(({ effect }) => effect);
    return effects && { body: { kind: "effects_before", tools: [tool.definition.name], effects }, readBack: tool.readBack! };
  });
  return (await Promise.all(read)).filter((look) => look !== null);
}

/**
 * The functions that read back what these calls did. An agent may wrap a tool again during the run,
 * such as for a fresh fake system. With two functions nobody can tell the effects of the calls apart.
 */
export function readBacks(calls: readonly Made[]): Set<ReadBack | null> {
  return new Set(calls.map((call) => call.through.readBack));
}

/**
 * Every write tool that the run called, read after its last call must be visible. `seen` has the last event
 * of each run that was on record before it looked: the reading covers the calls up to there and no others.
 */
export async function readEffects(living: Work, limitMs: number): Promise<EffectsRead> {
  const { work, seen } = living.now(); // before anything is read, or waited for
  const tools: string[] = [];
  const effects: Effect[] = [];
  for (const name of new Set(work.calls.map((call) => call.tool))) {
    const mine = work.calls.filter((call) => call.tool === name);
    const tool = work.tools.get(name) && mine[0]!.through; // and not the one of the start of the run
    if (!tool?.readBack || readBacks(mine).size > 1) continue;
    const actions = new Map<string, Action>();
    for (const call of mine) if (call.action) actions.set(call.action.key, call.action);
    if (mine.some((call) => !call.action)) continue; // nobody knows where to look
    for (const one of requested(work, tool.definition)) if (!actions.has(one.key)) actions.set(one.key, one);
    await settled(mine, tool.definition);
    const found = await find(tool, [...actions.values()].map((one) => one.identity), limitMs);
    if (!found || [...found.values()].some(({ whole }) => !whole)) continue;
    const known = attribute(work, tool.definition, mine, [...found.values()].map(({ effect }) => effect));
    if (!known) continue;
    tools.push(name);
    effects.push(...known);
  }
  return { kind: "effects_read", tools, effects, seen };
}

function requested(work: Work, tool: Definition): Action[] {
  return asked(work, tool).flatMap((request) => action(work.context, tool, request.fields) ?? []);
}

function asked(work: Work, tool: Definition): Request[] {
  return (work.context.requests ?? []).filter((request) => request.tool === tool.name);
}

async function settled(calls: readonly Made[], tool: Definition): Promise<void> {
  const last = Math.max(...calls.map((call) => call.ended_ms ?? call.started_ms + (tool.timeout_ms ?? 0)));
  const wait = last + (tool.read_back?.settle_ms ?? 0) - Date.now();
  if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
}

type Found = { readonly effect: Effect; readonly whole: boolean };

/** By id. Null if `read_back` fails, takes too long, or returns something else than whole records. */
async function find(tool: Tool, identities: readonly Fields[], limitMs: number): Promise<Map<string, Found> | null> {
  const found = new Map<string, Found>();
  try {
    for (const identity of identities) {
      const answer = await inTime(tool.readBack!(identity), limitMs);
      if (!Array.isArray(answer)) return null;
      for (const record of answer) {
        const one = foundIn(tool.definition, record);
        if (!one) return null;
        found.set(one.effect.id, one);
      }
    }
  } catch {
    return null;
  }
  return found;
}

function foundIn(tool: Definition, record: unknown): Found | null {
  if (!isPlain(record)) return null;
  const id = idText(record[tool.effect_id_field!]);
  if (id === null || [...tool.identity_fields, ...tool.content_fields].some((name) => record[name] === undefined)) return null;
  const { [tool.key_argument ?? ""]: key, ...rest } = record;
  const stored = payload(tool.key_argument === null ? record : rest, tool.redact);
  // The referee compares the arguments of the tool. One that is lost by accident would look like a
  // field that the target system does not have.
  const compared = Object.keys(tool.input_schema.properties ?? {})
    .filter((name) => rest[name] !== undefined && !tool.redact.includes(name) && !isSecret(name));
  const safeKey = tool.key_argument !== null && !tool.redact.includes(tool.key_argument) && typeof key === "string" && key.trim();
  return {
    effect: { id, tool: tool.name, call_id: null, idempotency_key: safeKey ? key : null, fields: (stored.value ?? {}) as Fields },
    whole: stored.state === "complete" || stored.state === "redacted" || compared.every((name) => has(stored, name)),
  };
}

/** An id as text, or null if it is none. */
export function idText(value: unknown): string | null {
  if (typeof value !== "string" && !Number.isSafeInteger(value)) return null;
  return String(value).trim() ? String(value) : null;
}

/**
 * Name the call behind each effect, by the strongest evidence there is: the tool reported it to a
 * call; it has the key that a call sent; or it is new, and only one call can have made it. Null if an
 * effect may be older than the run and that would matter.
 */
function attribute(work: Work, tool: Definition, calls: readonly Made[], effects: readonly Effect[]): Effect[] | null {
  const byId = new Map<string, string>();
  const byKey = new Map<string, string>();
  for (const call of calls) {
    if (call.effect_id !== null && !byId.has(call.effect_id)) byId.set(call.effect_id, call.call_id);
    if (call.idempotency_key !== null && !byKey.has(call.idempotency_key)) byKey.set(call.idempotency_key, call.call_id);
  }
  const out: Effect[] = [];
  const unclear = new Map<string, Action>();
  for (const effect of effects) {
    let maker = byId.get(effect.id) ?? byKey.get(effect.idempotency_key ?? "");
    if (maker === undefined) {
      const mine = action(work.context, tool, effect.fields);
      const look = work.before.get(tool.name);
      const before = look?.readBack === calls[0]!.through.readBack ? look.ids : null; // else it looked elsewhere
      if (!mine || !before || !requested(work, tool).some((one) => one.key === mine.key)) return null;
      if (before.has(effect.id)) {
        // An earlier run of the same task may have made it.
        if (work.context.task_id != null) unclear.set(mine.key, mine);
        continue;
      }
      const likely = calls.filter(
        (call) => call.mayHaveWritten && call.effect_id === null
          && call.action?.key === mine.key && call.action.content === mine.content,
      );
      maker = likely.length === 1 ? likely[0]!.call_id : undefined;
    }
    out.push({ ...effect, call_id: maker ?? null });
  }
  for (const [key, one] of unclear) {
    // That changes nothing if the new ones alone are too many.
    const fresh = out.filter((effect) => action(work.context, tool, effect.fields)?.key === key).length;
    const same = asked(work, tool).filter((request) => action(work.context, tool, request.fields)?.key === one.key);
    if (fresh <= Math.max(1, same.reduce((sum, request) => sum + request.count, 0))) return null;
  }
  return out;
}

async function inTime<T>(work: T | PromiseLike<T>, limitMs: number): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  const late = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error("read_back took too long")), limitMs);
  });
  try {
    return await Promise.race([work, late]);
  } finally {
    clearTimeout(timer);
  }
}
