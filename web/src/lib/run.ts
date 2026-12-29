// From the events of a run to what the page shows: calls in order, and repeated writes side by side.
//
// Nothing here decides if a run is good. The referee does that. This only says what the records say,
// and "unknown" wherever they say nothing.
import type {
  Claim, Delegation, Effect, Event, FaultApplied, Message, Passport, Request, RunEnded, RunResult, RunStarted, ShieldDecision,
  ToolCall, ToolDef, ToolResult,
} from "../api/types.ts";
import { times } from "./format.ts";
import { mainFinding } from "./results.ts";
import { canonical, readable, withAmounts, withNames } from "./text.ts";

type Seen<T> = { readonly run_id: string; readonly seq: number; readonly at: number | null; readonly body: T };

/** What the tool did for one call, as far as anyone can tell. */
export type Did =
  | { readonly kind: "stopped" } // PlotArmor answered or refused: the tool did not run
  | { readonly kind: "answered" } // a read that gave an answer
  | { readonly kind: "wrote"; readonly effects: readonly Effect[] } // read back from the target system
  | { readonly kind: "reported"; readonly effectId: string } // the tool says so, and nobody read it back
  | { readonly kind: "nothing"; readonly why: string }
  | { readonly kind: "waiting" } // the run is open, and the call is too
  | { readonly kind: "unknown"; readonly why: string };

export type Attempt = {
  readonly number: number; // the place of the call in the run, from 1
  readonly call: Seen<ToolCall>;
  readonly decision: Seen<ShieldDecision> | null;
  readonly faults: readonly Seen<FaultApplied>[];
  readonly result: Seen<ToolResult> | null;
  readonly did: Did;
  /** The tool wrote, or may have written, and the agent was not told. This is where repeats begin. */
  readonly replyLost: boolean;
};

export type ActionItem = {
  readonly kind: "action";
  readonly seq: number;
  readonly tool: string;
  readonly definition: ToolDef | null;
  readonly writes: boolean;
  /** The values that say which write it is. Null: the owner did not declare them, or the call lacks one. */
  readonly identity: Readonly<Record<string, unknown>> | null;
  readonly attempts: readonly Attempt[];
  readonly asked: number | null;
  readonly happened: number | null;
  /** Effects of the same write that no call of this run made, such as those of an earlier run. */
  readonly elsewhere: readonly Effect[];
};

export type Item =
  | ActionItem
  | { readonly kind: "message"; readonly seq: number; readonly at: number | null; readonly message: Message }
  | { readonly kind: "delegation"; readonly seq: number; readonly at: number | null; readonly delegation: Delegation }
  | { readonly kind: "gap"; readonly seq: number; readonly to: number }
  | { readonly kind: "end"; readonly seq: number; readonly at: number | null; readonly end: RunEnded };

export type RunView = {
  /** Every event once, in the order of `seq`. Whatever is shown comes from this list. */
  readonly events: readonly Event[];
  readonly start: Seen<RunStarted> | null;
  readonly end: Seen<RunEnded> | null;
  readonly items: readonly Item[];
  readonly final: Seen<Message> | null;
  readonly watched: boolean; // PlotArmor only watched, and was not set to stop anything
  readonly missing: number; // events that are known to be lost
};

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** One form for values that a repeated call may write differently, like `normal` in schema/action.py. */
function normal(value: unknown): unknown {
  if (typeof value === "string") return value.normalize("NFC").trim();
  if (Array.isArray(value)) return value.map(normal);
  if (isRecord(value) && !isRaw(value)) return Object.fromEntries(Object.entries(value).map(([name, item]) => [name, normal(item)]));
  return value;
}
// A number that JavaScript would round is kept in an object of its own. See parseJson.
const isRaw = (value: object) => (JSON as unknown as { isRawJSON?: (value: unknown) => boolean }).isRawJSON?.(value) ?? false;

const same = (a: unknown, b: unknown) => canonical(normal(a)) === canonical(normal(b));

/** Order comes from each run's sequence. Pages can overlap, and an event can be sent twice. */
function inOrder(events: readonly Event[]): Event[] {
  const runOrder = new Map<string, number>();
  for (const event of events) if (!runOrder.has(event.run_id)) runOrder.set(event.run_id, runOrder.size);
  return [...new Map(events.map((event) => [`${event.run_id}:${event.seq}`, event])).values()]
    .sort((a, b) => (runOrder.get(a.run_id)! - runOrder.get(b.run_id)!) || (a.seq - b.seq));
}

/** `cut`: there are more events than were loaded, so nothing can be counted and the start may be absent. */
export function readRun(received: readonly Event[], cut = false): RunView {
  const events = inOrder(received);
  const of = <K extends Event["body"]["kind"]>(kind: K) =>
    events.filter((event) => event.body.kind === kind)
      .map((event) => ({ run_id: event.run_id, seq: event.seq, at: event.at_ms, body: event.body as Extract<Event["body"], { kind: K }> }));

  const start = of("run_started")[0] ?? null;
  const rootRunId = start?.body.context.run_id ?? null;
  const end = of("run_ended").findLast((item) => item.run_id === rootRunId) ?? null;
  const tools = new Map([...of("run_started").flatMap((item) => item.body.tools), ...of("tool_added").map((item) => item.body.tool)].map((tool) => [tool.name, tool]));
  const decisions = new Map(of("shield_decision").map((item) => [item.body.call_id, item]));
  const results = new Map(of("tool_result").map((item) => [item.body.call_id, item]));
  const faults = of("fault_applied");
  const gaps = findGaps(events, cut, rootRunId);
  const missing = Math.max(end?.body.lost_events ?? 0, gaps.reduce((sum, gap) => sum + gap.to - gap.seq + 1, 0));

  const readings = of("effects_read");
  const readTools = new Set(readings.flatMap((item) => item.body.tools));
  // A system can be read more than once. The same record is still one record.
  const effects = [...Map.groupBy(readings.flatMap((item) => item.body.effects), (effect) => `${effect.tool} ${effect.id}`).values()]
    .map((group) => group.find((effect) => effect.call_id !== null) ?? group[0]!);
  const wasRead = (tool: string) => readTools.has(tool) && missing === 0 && !cut;
  // Found by key, because a run can have a thousand calls and as many effects.
  const effectsOfCall = Map.groupBy(effects, (effect) => `${effect.call_id} ${effect.tool}`);
  const effectsOfWrite = Map.groupBy(effects, (effect) => writeKey(effect.tool, effect.fields, tools.get(effect.tool)));
  const faultsOfCall = Map.groupBy(faults, (fault) => fault.body.call_id);

  const attempts = of("tool_call").map((call, index): Attempt => {
    const { call_id, tool } = call.body;
    const attempt = {
      number: index + 1,
      call,
      decision: decisions.get(call_id) ?? null,
      faults: faultsOfCall.get(call_id) ?? [],
      result: results.get(call_id) ?? null,
    };
    const definition = tools.get(tool) ?? null;
    const mine = effectsOfCall.get(`${call_id} ${tool}`) ?? [];
    const did = whatItDid(attempt, definition, mine, wasRead(tool), end !== null);
    const told = attempt.result?.body.status;
    const replyLost = isWrite(definition) && (did.kind === "wrote" || did.kind === "unknown") && told !== "ok" && (told !== undefined || end !== null);
    return { ...attempt, did, replyLost };
  });

  const asked = countRequests(start?.body.context.requests ?? null, tools);
  const items: Item[] = groupAttempts(attempts, tools).map((group): ActionItem => {
    const first = group[0]!;
    const { tool } = first.call.body;
    const definition = tools.get(tool) ?? null;
    const identity = identityOf(first.call.body, definition);
    const key = identity && writeKey(tool, identity, definition);
    const mine = key === null ? null : effectsOfWrite.get(key) ?? [];
    const callIds = new Set(group.map((attempt) => attempt.call.body.call_id));
    return {
      kind: "action",
      seq: first.call.seq,
      tool,
      definition,
      writes: isWrite(definition),
      identity,
      attempts: group,
      asked: key === null ? null : asked(tool, key),
      happened: mine && wasRead(tool) ? mine.length : null,
      elsewhere: (mine ?? []).filter((effect) => effect.call_id === null || !callIds.has(effect.call_id)),
    };
  });
  for (const { run_id, seq, at, body } of of("message")) if (rootRunId === null || run_id === rootRunId) items.push({ kind: "message", seq, at, message: body });
  for (const { seq, at, body } of of("delegation")) items.push({ kind: "delegation", seq, at, delegation: body });
  for (const { seq, to } of gaps) items.push({ kind: "gap", seq, to });
  if (end) items.push({ kind: "end", seq: end.seq, at: end.at, end: end.body });
  items.sort((a, b) => a.seq - b.seq);

  return { events, start, end, items, final: of("message").findLast((item) => item.run_id === rootRunId && item.body.final) ?? null, watched: start?.body.context.mode === "observe", missing };
}

/** A tool whose side effect nobody declared is never treated as a read. */
const isWrite = (tool: ToolDef | null) => tool?.side_effect !== "read";

function findGaps(events: readonly Event[], cut: boolean, rootRunId: string | null): { seq: number; to: number }[] {
  const gaps: { seq: number; to: number }[] = [];
  for (const [runId, mine] of Map.groupBy(events, (event) => event.run_id)) {
    const ordered = [...mine].sort((a, b) => a.seq - b.seq);
    let next = cut && (rootRunId === null || runId === rootRunId) ? (ordered[0]?.seq ?? 1) : 1;
    for (const { seq } of ordered) {
      if (seq > next) gaps.push({ seq: next, to: seq - 1 });
      next = seq + 1;
    }
  }
  return gaps;
}

function whatItDid(
  attempt: Pick<Attempt, "decision" | "faults" | "result">, tool: ToolDef | null, effects: readonly Effect[], wasRead: boolean, ended: boolean,
): Did {
  const decision = attempt.decision?.body;
  const result = attempt.result?.body;
  if (decision?.enforced && decision.decision !== "run") return { kind: "stopped" };
  if (effects.length) return { kind: "wrote", effects };
  if (!result && !ended) return { kind: "waiting" };
  const runs = attempt.faults.at(-1)?.body.executions;
  if (runs === 0) return { kind: "nothing", why: "The fault came first, so the tool did not run." };
  if (!isWrite(tool)) {
    return result?.status === "ok" ? { kind: "answered" } : { kind: "unknown", why: "No answer is on record. It only reads, so nothing changed." };
  }
  const declared = result?.error && tool?.errors && Object.hasOwn(tool.errors, result.error.code) ? tool.errors[result.error.code] : null;
  if (declared === "no_effect") return { kind: "nothing", why: "This error means that nothing was written." };
  if (wasRead) {
    if (result?.status === "ok") return { kind: "unknown", why: "The tool said it was done, but the target system has no record of it." };
    return { kind: "nothing", why: "The target system has no record of this call." };
  }
  if (result?.effect_id) return { kind: "reported", effectId: result.effect_id };
  if (!result) return { kind: "unknown", why: "The call never ended, and the target system was not read." };
  return { kind: "unknown", why: "It may have written something. The target system was not read." };
}

function identityOf(call: ToolCall, tool: ToolDef | null): Readonly<Record<string, unknown>> | null {
  const values = call.arguments.value;
  if (!tool?.identity_fields.length || !isRecord(values)) return null;
  if (tool.identity_fields.some((name) => values[name] === undefined || values[name] === null)) return null;
  return Object.fromEntries(tool.identity_fields.map((name) => [name, values[name]]));
}

/** One text for each write that the owner tells apart. Null: the values do not say which one it is. */
function writeKey(name: string, values: Readonly<Record<string, unknown>>, tool: ToolDef | null | undefined): string | null {
  if (!tool?.identity_fields.length || tool.identity_fields.some((field) => values[field] === undefined || values[field] === null)) return null;
  return `${name} ${canonical(tool.identity_fields.map((field) => normal(values[field])))}`;
}

/** How often the requests ask for a write. Null when a request leaves out what would tell. */
function countRequests(requests: readonly Request[] | null, tools: ReadonlyMap<string, ToolDef>) {
  const counts = new Map<string, number>();
  const unclear = new Set<string>();
  for (const request of requests ?? []) {
    const key = writeKey(request.tool, request.fields, tools.get(request.tool));
    if (key === null) unclear.add(request.tool);
    else counts.set(key, (counts.get(key) ?? 0) + request.count);
  }
  return (tool: string, key: string) => (requests === null || unclear.has(tool) ? null : counts.get(key) ?? 0);
}

/** Calls that are attempts at the same thing. For a write, the owner's fields say so. */
function groupAttempts(attempts: readonly Attempt[], tools: ReadonlyMap<string, ToolDef>): Attempt[][] {
  const groups: Attempt[][] = [];
  const byKey = new Map<string, Attempt[]>();
  const byCall = new Map<string, Attempt[]>();
  for (const attempt of attempts) {
    const call = attempt.call.body;
    const tool = tools.get(call.tool) ?? null;
    const values = isRecord(call.arguments.value) ? call.arguments.value : {};
    const write = isWrite(tool);
    const key = write ? writeKey(call.tool, values, tool) ?? attempt.decision?.body.action_key ?? null : `${call.tool} ${canonical(values)}`;
    const alike = key === null ? undefined : byKey.get(key);
    // A read with the same arguments is another try only if the one before had failed by then.
    const before = alike?.at(-1)?.result;
    const again = write || (before && before.body.status !== "ok" && before.seq < attempt.call.seq) ? alike : undefined;
    const group = (call.retry_of === null ? undefined : byCall.get(call.retry_of)) ?? again;
    const list = group ?? [];
    if (!group) groups.push(list);
    list.push(attempt);
    byCall.set(call.call_id, list);
    if (key !== null && !(write && alike)) byKey.set(key, list);
  }
  return groups;
}

// --- Comparing attempts ----------------------------------------------------------------------------

export type Field = {
  readonly name: string;
  readonly value: unknown;
  /** `identity` says which write it is, `content` must stay the same, and the rest is not compared. */
  readonly role: "identity" | "content" | "other";
  readonly changed: boolean; // against the first attempt
  readonly removed: boolean; // taken out before storage
};

export function fieldsOf(attempt: Attempt, first: Attempt, tool: ToolDef | null): Field[] {
  const { value, removed } = attempt.call.body.arguments;
  const values = isRecord(value) ? value : {};
  const firstValue = first.call.body.arguments.value;
  const before = isRecord(firstValue) ? firstValue : {};
  const role = (name: string) =>
    tool?.identity_fields.includes(name) ? "identity" : tool?.content_fields.includes(name) ? "content" : "other";
  const fields: Field[] = Object.keys(values).map((name) => ({
    name, value: values[name], role: role(name), removed: false,
    changed: attempt !== first && !same(values[name], before[name]),
  }));
  for (const name of removed) fields.push({ name, value: null, role: role(name), changed: false, removed: true });
  const order = { identity: 0, content: 1, other: 2 };
  return fields.sort((a, b) => order[a.role] - order[b.role]);
}

/** The numbers that the page gives to calls, by their ids. */
export const callNames = (view: RunView): ReadonlyMap<string, string> =>
  new Map(view.events.flatMap((event) => (event.body.kind === "tool_call" ? [event.body.call_id] : [])).map((id, index) => [id, `call ${index + 1}`]));

/** The write that a statement is about, if it happened more often than asked. The statement can be true all the same. */
export function surplusBehind(claim: Pick<Claim, "tool" | "subject">, view: RunView): ActionItem | null {
  const about = Object.entries(claim.subject);
  const fits = (item: ActionItem) => item.tool === claim.tool && about.length > 0 && about.every(([name, value]) => same(item.identity?.[name], value));
  return view.items.find((item): item is ActionItem =>
    item.kind === "action" && item.asked !== null && item.happened !== null && item.happened > item.asked && fits(item)) ?? null;
}

/** What PlotArmor said about a call, with the numbers that the page gives to the calls of this run. */
export function inThisRun(reason: string, view: RunView): string {
  const calls = view.items.flatMap((item) => (item.kind === "action" ? item.attempts : []));
  return reason.replace(/\b(call) (\S+) in run (\S+)/gi, (whole, word: string, call: string, run: string) => {
    const known = run === view.events[0]?.run_id && calls.find((attempt) => attempt.call.body.call_id === call);
    return known ? `${word} ${known.number}` : whole;
  });
}

// --- One sentence ----------------------------------------------------------------------------------

export type Headline = { readonly text: string; readonly more: string | null };

export const nameOf = (item: ActionItem) => {
  const values = Object.values(item.identity ?? {}).flat().filter((value) => typeof value === "string" || typeof value === "number");
  const target = values.map((value) => (/\s/.test(String(value)) ? `“${value}”` : value)).join(", ");
  return target ? `${readable(item.tool)} for ${target}` : readable(item.tool);
};

/** The first thing to know about a run. It repeats the records and the referee, and adds no judgement. */
export function headline(view: RunView, passport: Pick<Passport, "final" | "lost_events">, result: RunResult | null): Headline {
  const writes = view.items.filter((item): item is ActionItem => item.kind === "action" && item.writes);
  const plain = (text: string) => withAmounts(withNames(text, callNames(view)));
  const stopped = writes.flatMap((item) => item.attempts.filter((attempt) => attempt.did.kind === "stopped").map((attempt) => ({ item, attempt })));

  const handedOver = view.items.some((item) => item.kind === "delegation") ? "It handed work to another agent, which has its own run." : null;

  const twice = writes.find((item) => item.happened !== null && item.asked !== null && item.happened > item.asked && item.happened > 1);
  if (twice) return { text: `${nameOf(twice)} happened ${times(twice.happened!)}. ${twice.asked ? `It was asked for ${times(twice.asked)}.` : "No request asked for it."}`, more: [onlyWatched(twice, view.watched), handedOver].filter(Boolean).join(" ") || null };

  if (!passport.final) return { text: "This run is not finished.", more: "What you see is on record so far. The checks run when it ends." };

  const lie = result?.receipts.find((receipt) => receipt.label === "contradicted");
  if (lie) return { text: "The agent said something that the records contradict.", more: `It said: “${lie.text}”` };

  if (view.missing) return { text: "A part of this run is missing.", more: `${view.missing} events were lost, so what the run changed cannot be told.` };

  const open = writes.find((item) => item.attempts.some((attempt) => attempt.did.kind === "unknown"));
  if (open) {
    const refused = open.attempts.filter((attempt) => attempt.did.kind === "stopped").length;
    return {
      text: `Nobody can tell if “${nameOf(open)}” happened.`,
      more: refused ? `PlotArmor refused ${refused === 1 ? "the repeat" : `${refused} repeats`}. A person has to check the target system.` : "The call never got a clear end, and the target system was not read.",
    };
  }
  if (stopped.length) {
    const { item, attempt } = stopped[0]!;
    const finding = result && mainFinding(result);
    const others = (stopped.length > 1 ? ` ${stopped.length} calls were stopped in this run.` : "") + (finding ? ` A check is open: ${plain(finding.summary)}` : "");
    if (attempt.decision!.body.decision === "refuse_conflict") {
      return { text: `${nameOf(item)} happened ${countOf(item)}. A repeat with other content was refused.`, more: others.trim() || null };
    }
    return { text: `${nameOf(item)} was tried ${times(item.attempts.length + (item.attempts.length === 1 ? 1 : 0))} and happened ${countOf(item)}.`, more: `PlotArmor stopped the repeat.${others}` };
  }
  const short = writes.find((item) => item.happened !== null && item.asked !== null && item.happened < item.asked);
  if (short) return { text: `${nameOf(short)} was asked for ${times(short.asked!)} and happened ${times(short.happened!)}.`, more: null };

  const left = (view.start?.body.context.requests ?? []).find((request) => !view.items.some((item) => item.kind === "action" && item.tool === request.tool));
  if (left) return { text: `${readable(left.tool)} was asked for, and this run did not do it.`, more: handedOver };

  const finding = result && mainFinding(result);
  if (finding && result?.verdict === "WARN" && !finding.required) {
    const done = writes.find((item) => item.happened !== null && item.asked !== null && item.happened === item.asked);
    return {
      text: done ? `${nameOf(done)} happened ${countOf(done)}, as asked.` : "Everything that was asked for happened.",
      more: plain(finding.summary),
    };
  }
  // The task was done, and the page says Block. Without a word about it, one of the two looks wrong.
  const lucky = finding?.check === "toolcert.idempotency" && writes.find((item) =>
    item.tool === finding.subject && item.happened !== null && item.happened > 0 && item.happened === item.asked);
  if (finding && lucky) {
    const risk = lucky.attempts.length > 1 ? "trying it again was not safe" : "a second try would not be safe";
    return {
      text: `${nameOf(lucky)} happened ${countOf(lucky)}, but ${risk}.`,
      more: `The task was done this time. It is no pass all the same, because the next time it can go wrong. ${plain(finding.summary)}`,
    };
  }
  if (finding) return { text: plain(finding.summary), more: handedOver };
  if (!result) return { text: "This run has no result.", more: "The records are below. No rule has checked them." };
  if (writes.length === 1) return { text: `${nameOf(writes[0]!)} happened ${countOf(writes[0]!)}, as asked.`, more: null };
  return { text: writes.length ? "Everything that was asked for happened, and nothing more." : "This run changed nothing.", more: null };
}

const countOf = (item: ActionItem) => (item.happened === null ? "an unknown number of times" : times(item.happened));

const onlyWatched = (item: ActionItem, watched: boolean) =>
  item.attempts.some((attempt) => attempt.decision && !attempt.decision.body.enforced && attempt.decision.body.decision !== "run")
    ? "PlotArmor only watched this run. In guard mode it would have stopped the repeat."
    : watched ? "PlotArmor only watched this run. It was not set to stop anything." : null;
