// One run of an agent: what the program tells about it, and the calls that belong to it.
import { AsyncLocalStorage } from "node:async_hooks";
import { randomUUID } from "node:crypto";

import { canonical } from "./canonical.ts";
import { actionOf, idText, type Made, readBacks, readBefore, readEffects, Work } from "./effects.ts";
import type { EffectsRead, ModelUsage, RunContext, RunEnded } from "./contract.ts";
import type { EventSink } from "./files.ts";
import { type Body, Clock, RunLog, tell, type Warn } from "./log.ts";
import { errorInfo, errorName, fieldOf, isPlain, parsed, payload } from "./payload.ts";
import { holdsSecret } from "./secrets.ts";
import type { Receipts, Sampler } from "./sampling.ts";
import type { Tool } from "./tool.ts";

/** What the program knows about the next call. The ids are those that the model gave the calls. */
export type About = {
  readonly model_call_id?: string;
  readonly retry_of?: string;
  readonly fallback_for?: string;
};

/** Leave out what you do not know: it is then unknown, not zero. */
export type Usage = Partial<Omit<ModelUsage, "kind" | "usage_id" | "model">> & { readonly cost_usd?: number };

type Place = { readonly run: Run; readonly call_id: string | null; readonly about: About };

const places = new AsyncLocalStorage<Place | undefined>();

/** The run that this code belongs to. Work that goes on after its run has ended belongs to none. */
export function currentRun(): Run | null {
  const run = places.getStore()?.run;
  return run?.isOpen ? run : null;
}

export type Setup = {
  readonly sink: EventSink;
  readonly tools: ReadonlyMap<string, Tool>;
  readonly sampler: Sampler;
  readonly warn: Warn;
  readonly readTimeoutMs: number;
};

export class Run {
  readonly context: RunContext;
  readonly #setup: Setup;
  readonly #log: RunLog;
  readonly #work: Work;
  readonly #clock: Clock;
  readonly #parent: Run | null;
  readonly #own = new Set<string>(); // the tools whose definition is on record for this run
  readonly #called = new Set<string>();
  readonly #callIds = new Map<string, string>(); // by the id that the model gave the call
  #open = true;
  #found = false; // a reader gets to this run from the first one
  #receipts: Receipts | null = null;

  /** Use `armor.run(...)`. */
  constructor(setup: Setup, context: RunContext, parent: Run | null) {
    this.#setup = setup;
    this.#parent = parent;
    const tools = [...setup.tools.values()];
    this.context = context.requests === parent?.context.requests ? context : withoutSecrets(context, setup);
    this.#work = parent ? parent.#work : new Work(this.context);
    this.#clock = parent ? parent.#clock : new Clock();
    for (const tool of tools) this.#define(tool);
    this.#log = new RunLog(setup.sink, this.context, tools.map((tool) => tool.definition), setup.warn, this.#clock);
  }

  get id(): string {
    return this.context.run_id;
  }

  get isOpen(): boolean {
    return this.#open;
  }

  /** How many events could not be stored. Above 0, this run cannot get a PASS. */
  get lostEvents(): number {
    return this.#log.lost;
  }

  /** Whether this run gets receipts. Known when it has ended. */
  get receipts(): Receipts | null {
    return this.#receipts;
  }

  // --- What only the program knows ---

  /** Record a message that is part of the run, such as the task. */
  message(content: unknown, role: "user" | "system" | "agent" = "user"): void {
    this.#note(() => ({ kind: "message", message_id: newId("message"), role, content: payload(content), final: false }));
  }

  /** Record the message that the user received at the end. Its claims are checked. */
  final(content: unknown): void {
    this.#note(() => ({ kind: "message", message_id: newId("message"), role: "agent", content: payload(content), final: true }));
  }

  /** Record one model turn. `chose` holds the ids that the model gave the tool calls of this turn. */
  usage(model: string, usage: Usage = {}): void {
    this.#note(() => {
      const { cost_usd: dollars, ...given } = usage;
      return {
        kind: "model_usage", usage_id: newId("usage"), model,
        input_tokens: null, output_tokens: null, cached_input_tokens: null, chose: [],
        cost_microusd: dollars === undefined ? null : microusd(dollars),
        ...given,
      };
    });
  }

  /** Around one tool call: the id that the model gave it, and the earlier call that it repeats. */
  calling<T>(about: About, call: () => T): T {
    return places.run({ run: this, call_id: places.getStore()?.call_id ?? null, about }, call);
  }

  /**
   * Read back what this run and its sub-agents wrote, and record it. Call it after the last tool call,
   * also after the end of the run. It waits until each write must be visible, and never throws.
   */
  async readEffects(): Promise<EffectsRead> {
    if (this.#parent) return this.#parent.readEffects(); // only the first run is judged, with all its work
    try {
      // Outside of every run: what `read_back` calls is no call of the agent.
      const body = await places.run(undefined, () => readEffects(this.#work, this.#setup.readTimeoutMs));
      this.#log.record(body);
      const missing = [...this.#work.tools.values()]
        .filter((tool) => tool?.readBack && this.#work.calls.some((call) => call.tool === tool.definition.name))
        .map((tool) => tool!.definition.name).filter((name) => !body.tools.includes(name));
      if (missing.length) {
        tell(this.#setup.warn, `PlotArmor could not read back ${missing.join(", ")} for run ${this.id}, or an older record may be counted as new`);
      }
      return body;
    } catch (error) {
      this.#log.lose(error);
      return { kind: "effects_read", tools: [], effects: [] };
    }
  }

  // --- For Armor ---

  /** Everything before the first line of the agent. */
  async start(readBeforeRun: boolean): Promise<void> {
    this.startNow();
    if (!readBeforeRun || this.#parent) return;
    try {
      for (const { body, readBack } of await readBefore(this.#work, this.#setup.readTimeoutMs)) {
        // What is not on record must not be relied on.
        if (!this.#log.record(body)) continue;
        this.#work.before.set(body.tools[0]!, { readBack, ids: new Set(body.effects.map((effect) => effect.id)) });
      }
    } catch (error) {
      this.#log.lose(error);
    }
  }

  startNow(): void {
    this.#found = this.#parent ? this.#parent.#delegated(this) && this.#parent.#found : true;
    // A reading must not claim to have seen what nobody will find: then it would count for nothing.
    if (this.#found) this.#work.logs.push(this.#log);
    this.#log.start();
  }

  inside<T>(body: () => T): T {
    return places.run({ run: this, call_id: null, about: {} }, body);
  }

  end(outcome: RunEnded["outcome"], reason = ""): void {
    if (!this.#open) return;
    this.#open = false;
    this.#receipts = this.#setup.sampler.decide(this.id, this.#called);
    this.#log.end(outcome, [reason, this.#receipts.reason].filter(Boolean).join("; "));
  }

  lose(why: unknown): void {
    this.#log.lose(why);
  }

  /** Make the call. The agent gets what the tool gives, whatever goes wrong here. */
  call(tool: Tool, args: readonly unknown[], execute: () => unknown, done: (error?: { readonly thrown: unknown }) => void): unknown {
    const id = newId("call");
    const made = this.#begin(tool, id, args);
    const hide = holdsSecret(args, tool.definition.redact, parsed);
    const started = performance.now();
    const failed = (thrown: unknown) => {
      this.#failed(tool, id, made, hide, thrown, performance.now() - started);
      done({ thrown });
    };
    const ended = (result: unknown) => {
      this.#ended(tool, id, made, result, performance.now() - started);
      done();
    };
    let result: unknown;
    try {
      result = places.run({ run: this, call_id: id, about: {} }, execute);
    } catch (error) {
      failed(error);
      throw error;
    }
    if (isThenable(result)) {
      // `then` is called once. For some objects, such as a query, each call makes the write again.
      return Promise.resolve(result).then(
        (value) => {
          ended(value);
          return value;
        },
        (error: unknown) => {
          failed(error);
          throw error;
        },
      );
    }
    if (isUnfinished(result)) done(); // nobody knows yet how it ends, so it stays a call that never ended
    else ended(result);
    return result;
  }

  // --- Recording ---

  #begin(tool: Tool, id: string, args: readonly unknown[]): Made | null {
    try {
      const { definition } = tool;
      this.#calls(definition.name);
      this.#define(tool, true);
      const about = places.getStore()?.about ?? {};
      // Frameworks pass one object with the arguments first. Anything else has no names.
      const sent = isPlain(args[0]) ? args[0] : Object.fromEntries(args.map((value, i) => [`argument_${i + 1}`, value]));
      const stored = payload(sent, definition.redact);
      const given = definition.key_argument === null ? undefined : fieldOf(sent, definition.key_argument);
      const key = definition.redact.includes(definition.key_argument ?? "") ? null : idText(given);
      const made: Made = {
        tool: definition.name, through: tool, call_id: id, action: actionOf(this.context, definition, stored), idempotency_key: key,
        started_ms: Date.now(), ended_ms: null, effect_id: null, mayHaveWritten: true,
      };
      const others = this.#work.calls.filter((call) => call.tool === definition.name);
      this.#work.calls.push(made);
      if (readBacks(others).size === 1 && readBacks([...others, made]).size === 2) {
        tell(this.#setup.warn, `${definition.name} was wrapped again during run ${this.id}, and both were called with a ` +
          "read_back of their own. Nobody can tell what each of them did, so it is not read back. Wrap it once for each run, or give both the same read_back function");
      }
      this.#log.record({
        kind: "tool_call", call_id: id, tool: definition.name, tool_version: definition.version, arguments: stored,
        idempotency_key: key,
        model_call_id: about.model_call_id ?? null,
        retry_of: this.#callIds.get(about.retry_of ?? "") ?? null,
        fallback_for: this.#callIds.get(about.fallback_for ?? "") ?? null,
      });
      if (about.model_call_id !== undefined) this.#callIds.set(about.model_call_id, id);
      return made;
    } catch (error) {
      this.#log.lose(error);
      return null;
    }
  }

  #ended(tool: Tool, id: string, made: Made | null, result: unknown, ms: number): void {
    this.#note(() => {
      const { effect_id_field: field, redact } = tool.definition;
      const effect = field === null || redact.includes(field) ? null : idText(fieldOf(result, field));
      if (made) [made.ended_ms, made.effect_id] = [Date.now(), effect];
      return {
        kind: "tool_result", call_id: id, status: "ok", duration_ms: Math.floor(ms),
        result: payload(result, redact), error: null, effect_id: effect,
      };
    }, true);
  }

  #failed(tool: Tool, id: string, made: Made | null, hide: boolean, thrown: unknown, ms: number): void {
    this.#note(() => {
      const { status, error } = errorInfo(thrown, hide, tool.definition.errors);
      if (made) [made.ended_ms, made.mayHaveWritten] = [Date.now(), tool.definition.errors[error.code] !== "no_effect"];
      return {
        kind: "tool_result", call_id: id, status, duration_ms: Math.floor(ms), result: null, error, effect_id: null,
      };
    }, true);
  }

  #note(make: () => Body, ofCall = false): void {
    if (!this.#open && !ofCall) {
      tell(this.#setup.warn, `Something was recorded for run ${this.id} after its end. This run cannot get a PASS`);
    }
    try {
      this.#log.record(make());
    } catch (error) {
      this.#log.lose(error); // a wrong token count must not stop the agent
    }
  }

  #define(tool: Tool, late = false): void {
    const { definition } = tool;
    const text = JSON.stringify(definition);
    if (this.#own.has(text)) return;
    this.#own.add(text);
    this.#work.add(tool);
    if (late) this.#log.record({ kind: "tool_added", tool: definition });
  }

  #calls(name: string): void {
    this.#called.add(name);
    if (this.#parent) this.#parent.#calls(name);
  }

  #delegated(child: Run): boolean {
    return this.#log.record({
      kind: "delegation", child_run_id: child.id, child_agent: child.context.agent.name,
      call_id: places.getStore()?.call_id ?? null,
    });
  }
}

/** A call id is unique in its run, a run id everywhere. */
export function newId(kind: string): string {
  const text = randomUUID().replaceAll("-", "");
  return `${kind}-${kind === "run" ? text : text.slice(0, 16)}`;
}

/** Rounded up, so that a cost never looks smaller than it is. Exact, as with Decimal in Python. */
export function microusd(dollars: number): number {
  const [digits = "", exponent] = dollars.toExponential().split("e");
  const [whole = "", part = ""] = digits.split(".");
  const shift = Number(exponent) - part.length + 6;
  const [amount, scale] = [BigInt(whole + part), 10n ** BigInt(Math.abs(shift))];
  return Number(shift >= 0 ? amount * scale : (amount + scale - 1n) / scale);
}

export function outcomeOf(error: unknown): [RunEnded["outcome"], string] {
  const name = errorName(error); // and not what `error.name` says, which can hold data
  return [name === "AbortError" ? "cancelled" : "failed", name];
}

function isThenable(value: unknown): value is PromiseLike<unknown> {
  try {
    return typeof (value as { then?: unknown } | null | undefined)?.then === "function";
  } catch {
    return false;
  }
}

/** It gives its result in parts, later. */
function isUnfinished(value: unknown): boolean {
  if (typeof value !== "object" || value === null) return false;
  try {
    return Symbol.asyncIterator in value || Object.prototype.toString.call(value) === "[object Generator]";
  } catch {
    return false; // a proxy that throws when somebody looks at it. It is the result all the same
  }
}

// The redacted fields of each tool that this program has wrapped, by organization, project and name. A run
// can be asked for something that only a sub-agent has a tool for, and that agent has its own Armor.
const redacted = new Map<string, Set<string>>();
const nameOf = (scope: RunContext, tool: string) => canonical([scope.org_id, scope.project_id, tool]);

export function noteWrapped(scope: RunContext, { definition }: Tool): void {
  const name = nameOf(scope, definition.name);
  redacted.set(name, new Set([...(redacted.get(name) ?? []), ...definition.redact]));
}

/**
 * For storage. A request repeats the arguments of its tool, so the same fields are taken out. If the
 * tool is not wrapped yet, nobody knows which, and the request is stored without any field.
 */
function withoutSecrets(context: RunContext, { tools, warn }: Setup): RunContext {
  const unknown = new Set<string>();
  const requests = context.requests?.map((request) => {
    const elsewhere = redacted.get(nameOf(context, request.tool));
    const redact = tools.get(request.tool)?.definition.redact ?? (elsewhere && [...elsewhere]);
    if (!redact) unknown.add(request.tool);
    return { ...request, fields: (redact ? payload(request.fields, redact).value ?? {} : {}) as Record<string, unknown> };
  });
  if (unknown.size) {
    tell(warn, `The requests for ${[...unknown].join(", ")} are recorded without their fields, because no tool of that name ` +
      "is wrapped yet. Wrap the tools before the run starts");
  }
  return { ...context, requests: requests ?? null };
}
