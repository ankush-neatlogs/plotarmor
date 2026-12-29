import { describe, expect, it } from "vitest";
import { examples } from "../../mock/api.ts";
import type { Event } from "../../src/api/types.ts";
import { fieldsOf, headline, inThisRun, readRun, surplusBehind, type ActionItem } from "../../src/lib/run.ts";

const load = (id: string) => ({
  events: examples.events[id]!,
  result: examples.results[id] ?? null,
  passport: examples.passports.find((item) => item.run_id === id)!,
});
const view = (id: string) => readRun(load(id).events);
const writes = (id: string) => view(id).items.filter((item): item is ActionItem => item.kind === "action" && item.writes);
const says = (id: string) => headline(view(id), load(id).passport, load(id).result);
const change = (events: readonly Event[], edit: (body: Event["body"]) => Event["body"] | null) =>
  events.flatMap((event) => { const body = edit(event.body); return body ? [{ ...event, body }] : []; })
    .map((event, index) => ({ ...event, seq: index + 1 }));

describe("grouping calls into attempts", () => {
  it("puts a stopped repeat beside the write that it repeats", () => {
    const [refund, ...others] = writes("run-build-1.4.0-lost-reply");
    expect(others).toEqual([]);
    expect(refund!.attempts.map((attempt) => [attempt.number, attempt.did.kind, attempt.replyLost])).toEqual([[2, "wrote", true], [3, "stopped", false]]);
    expect([refund!.asked, refund!.happened]).toEqual([1, 1]);
    expect(refund!.attempts[0]!.faults).toHaveLength(1);
  });

  it("shows both effects when PlotArmor only watched", () => {
    const [refund] = writes("run-build-1.5.0-lost-reply");
    expect(refund!.attempts.map((attempt) => attempt.did.kind)).toEqual(["wrote", "wrote"]);
    expect([refund!.asked, refund!.happened]).toEqual([1, 2]);
  });

  it("keeps two writes that were both asked for, and the third that was not, in one group", () => {
    const [refund, ...others] = writes("run-build-1.4.0-two-parcels");
    expect(others).toEqual([]);
    expect(refund!.attempts.map((attempt) => attempt.did.kind)).toEqual(["wrote", "wrote", "stopped"]);
    expect([refund!.asked, refund!.happened]).toEqual([2, 2]);
  });

  it("groups without the Shield too, by what the owner says identifies the write", () => {
    const events = change(load("run-build-1.5.0-lost-reply").events, (body) =>
      body.kind === "shield_decision" ? null : body.kind === "tool_call" ? { ...body, retry_of: null } : body);
    const groups = readRun(events).items.filter((item): item is ActionItem => item.kind === "action" && item.writes);
    expect(groups).toHaveLength(1);
    expect(groups[0]!.attempts).toHaveLength(2);
  });

  it("does not join writes to different things", () => {
    const events = change(load("run-build-1.5.0-lost-reply").events, (body) =>
      body.kind === "shield_decision" ? null
        : body.kind === "tool_call" && body.call_id === "call-3"
          ? { ...body, retry_of: null, arguments: { ...body.arguments, value: { ...(body.arguments.value as object), order_id: "order-9" } } } : body);
    expect(readRun(events).items.filter((item) => item.kind === "action" && item.writes)).toHaveLength(2);
  });

  it("joins a read that was tried again after a timeout", () => {
    const reads = view("run-ticket-2081").items.filter((item) => item.kind === "action" && !item.writes) as ActionItem[];
    expect(reads.map((read) => read.attempts.length)).toEqual([2]);
  });
});

describe("the order of events", () => {
  const shuffled = (events: readonly Event[], seed: number) => {
    const out = [...events];
    for (let i = out.length - 1; i > 0; i -= 1) {
      seed = (seed * 48271) % 2147483647;
      const j = seed % (i + 1);
      [out[i], out[j]] = [out[j]!, out[i]!];
    }
    return out;
  };

  it("comes from seq only, whatever order they arrive in", () => {
    for (const [id, events] of Object.entries(examples.events)) {
      const wanted = readRun(events);
      expect(readRun(events.toReversed()), id).toEqual(wanted);
      for (const seed of [1, 7, 99]) expect(readRun(shuffled(events, seed)), id).toEqual(wanted);
    }
  });

  it("invents no gap when pages come in another order or overlap", () => {
    const { events, passport, result } = load("run-build-1.4.0-lost-reply");
    const run = readRun([...events.slice(8), ...events.slice(0, 11)]);
    expect(run).toEqual(readRun(events));
    expect(run.missing).toBe(0);
    expect(headline(run, passport, result).text).toMatch(/tried twice and happened once/);
  });

  it("still finds a real gap in a shuffled run", () => {
    const events = shuffled(load("run-build-1.4.0-lost-reply").events.filter((event) => event.seq !== 4 && event.seq !== 5 && event.seq !== 12), 5);
    const run = readRun(events);
    expect(run.items.filter((item) => item.kind === "gap")).toEqual([{ kind: "gap", seq: 4, to: 5 }, { kind: "gap", seq: 12, to: 12 }]);
    expect(run.missing).toBe(3);
  });

  it("does not take events that were not loaded for lost ones, and counts nothing", () => {
    const events = load("run-build-1.4.0-lost-reply").events.filter((event) => event.seq > 6);
    expect(readRun(events, true).missing).toBe(0);
    expect(readRun(events, false).missing).toBe(6);
    const [refund] = readRun(load("run-build-1.4.0-lost-reply").events, true).items.filter((item): item is ActionItem => item.kind === "action" && item.writes);
    expect(refund!.happened).toBeNull();
  });
});

// --- Runs made for one question each ---------------------------------------------------------------

type Call = { id: string; order?: string; amount?: number; key?: string; retry?: string; effect?: string | null; status?: "ok" | "timeout" | "error" | null };

/** Observed refunds. `parallel`: every call begins before the first one ends. */
function refunds(calls: readonly Call[], { asked = 1, parallel = false, ended = true } = {}): Event[] {
  const [started] = load("run-build-1.5.0-lost-reply").events;
  const start = started!.body as Extract<Event["body"], { kind: "run_started" }>;
  const args = (call: Call) => ({ order_id: call.order ?? "order-1", amount_minor: call.amount ?? 500, currency: "USD", request_key: call.key ?? call.id });
  const orders = [...new Set(calls.map((call) => call.order ?? "order-1"))];
  const requests = orders.map((order) => ({ id: order, source: "ticket", tool: "create_refund", fields: { order_id: order }, count: asked }));
  const begin = (call: Call): Event["body"] => ({
    kind: "tool_call", call_id: call.id, tool: "create_refund", tool_version: "1", idempotency_key: null, model_call_id: null,
    retry_of: call.retry ?? null, fallback_for: null, arguments: { state: "complete", value: args(call), removed: [], sha256: null },
  });
  const finish = (call: Call): Event["body"][] => call.status === null ? [] : [{
    kind: "tool_result", call_id: call.id, status: call.status ?? "ok", duration_ms: 10, effect_id: null, effect_hidden: false,
    result: (call.status ?? "ok") === "ok" ? { state: "complete", value: {}, removed: [], sha256: null } : null,
    error: (call.status ?? "ok") === "ok" ? null : { code: "timeout", message: "" },
  }];
  const effects = calls.filter((call) => call.effect).map((call) => ({ id: call.effect!, tool: "create_refund", call_id: call.id, idempotency_key: null, fields: args(call) }));
  const bodies: Event["body"][] = [
    { ...start, context: { ...start.context, requests } },
    ...(parallel ? [...calls.map(begin), ...calls.flatMap(finish)] : calls.flatMap((call) => [begin(call), ...finish(call)])),
    ...(ended ? [{ kind: "effects_read" as const, tools: ["create_refund"], effects, seen: null }, { kind: "run_ended" as const, outcome: "completed" as const, lost_events: 0, reason: "", unfired_faults: [] }] : []),
  ];
  return bodies.map((body, index) => ({ ...started!, seq: index + 1, at_ms: 1_000 + index, body }));
}
const actions = (events: Event[]) => readRun(events).items.filter((item): item is ActionItem => item.kind === "action");
const closed = { final: true, lost_events: 0 };

describe("runs that are easy to get wrong", () => {
  it("three attempts at one write are one group in order", () => {
    const [group, ...others] = actions(refunds([{ id: "a", status: "timeout" }, { id: "b", status: "timeout" }, { id: "c", effect: "r1" }]));
    expect(others).toEqual([]);
    expect(group!.attempts.map((attempt) => [attempt.number, attempt.did.kind])).toEqual([[1, "nothing"], [2, "nothing"], [3, "wrote"]]);
    expect([group!.asked, group!.happened]).toEqual([1, 1]);
  });

  it("two identical writes that were both asked for are not a duplicate", () => {
    const events = refunds([{ id: "a", effect: "r1" }, { id: "b", effect: "r2" }], { asked: 2 });
    expect(actions(events).map((item) => [item.asked, item.happened, item.attempts.length])).toEqual([[2, 2, 2]]);
    expect(headline(readRun(events), closed, null).text).toBe("This run has no result.");
    const twice = refunds([{ id: "a", effect: "r1" }, { id: "b", effect: "r2" }], { asked: 1 });
    expect(headline(readRun(twice), closed, null).text).toBe("Create refund for order-1 happened twice. It was asked for once.");
  });

  it("the sentence names things that are lists or have spaces so that it can be read", () => {
    const events = refunds([{ id: "a", effect: "r1" }, { id: "b", effect: "r2" }]).map((event) => JSON.parse(JSON.stringify(event).replaceAll('"order-1"', '["ada@example.test","My order"]')) as Event);
    expect(headline(readRun(events), closed, null).text).toBe("Create refund for ada@example.test, “My order” happened twice. It was asked for once.");
  });

  it("parallel calls keep their own results and effects", () => {
    const [same, ...none] = actions(refunds([{ id: "a", effect: "r1" }, { id: "b", effect: "r2" }], { parallel: true }));
    expect(none).toEqual([]);
    expect(same!.attempts.map((attempt) => [attempt.call.body.call_id, attempt.result!.body.call_id, attempt.did.kind === "wrote" && attempt.did.effects[0]!.id])).toEqual([["a", "a", "r1"], ["b", "b", "r2"]]);
    expect(same!.attempts[1]!.call.seq).toBeLessThan(same!.attempts[0]!.result!.seq);
    const different = actions(refunds([{ id: "a", order: "order-1", effect: "r1" }, { id: "b", order: "order-2", effect: "r2" }], { parallel: true }));
    expect(different.map((item) => [item.asked, item.happened])).toEqual([[1, 1], [1, 1]]);
  });

  it("two parallel reads with the same arguments are not a retry", () => {
    const read = (event: Event): Event => event.body.kind === "run_started" ? { ...event, body: { ...event.body, tools: event.body.tools.map((tool) => ({ ...tool, side_effect: "read" as const })) } } : event;
    const calls = [{ id: "a", key: "k", status: "timeout" as const }, { id: "b", key: "k" }];
    expect(actions(refunds(calls, { parallel: true }).map(read))).toHaveLength(2);
    expect(actions(refunds(calls).map(read))).toHaveLength(1);
  });

  it("a call that never ended is waiting in an open run and unknown in one that ended", () => {
    expect(actions(refunds([{ id: "a", status: null }], { ended: false }))[0]!.attempts[0]!.did.kind).toBe("waiting");
    const unread = refunds([{ id: "a", status: null }]).filter((event) => event.body.kind !== "effects_read").map((event, index) => ({ ...event, seq: index + 1 }));
    expect(actions(unread)[0]!.attempts[0]).toMatchObject({ did: { kind: "unknown" }, replyLost: true });
    // Read back later, its effect is known, and that nobody told the agent too.
    expect(actions(refunds([{ id: "a", status: null, effect: "r1" }]))[0]!.attempts[0]).toMatchObject({ did: { kind: "wrote" }, replyLost: true });
  });

  it("the same write with another amount is the same write, and a duplicate when both happened", () => {
    const [group, ...others] = actions(refunds([{ id: "a", amount: 500, effect: "r1" }, { id: "b", amount: 900, effect: "r2" }]));
    expect(others).toEqual([]);
    expect([group!.asked, group!.happened]).toEqual([1, 2]);
  });

  it("a thousand calls are read at once", () => {
    const one = refunds(Array.from({ length: 1_000 }, (_, i) => ({ id: `c${i}`, status: i === 999 ? "ok" as const : "timeout" as const, effect: i === 999 ? "r" : null })));
    const many = refunds(Array.from({ length: 1_000 }, (_, i) => ({ id: `c${i}`, order: `order-${i}`, effect: `r${i}` })));
    const began = performance.now();
    expect(actions(one).map((item) => item.attempts.length)).toEqual([1_000]);
    expect(actions(many).every((item) => item.asked === 1 && item.happened === 1)).toBe(true);
    expect(performance.now() - began).toBeLessThan(1_000);
  });
});

describe("what nobody knows", () => {
  it("does not count effects that were never read back", () => {
    const [email] = writes("run-welcome-77");
    expect(email!.happened).toBeNull();
    expect(email!.attempts.map((attempt) => attempt.did.kind)).toEqual(["unknown", "stopped", "stopped"]);
  });

  it("does not count requests that were never recorded", () => {
    const [email] = writes("run-renewal-318");
    expect([email!.asked, email!.happened]).toEqual([null, null]);
    expect(email!.attempts[0]!.did).toEqual({ kind: "reported", effectId: "email-20877" });
  });

  it("does not trust a count when events are missing", () => {
    const events = change(load("run-build-1.4.0-lost-reply").events, (body) => (body.kind === "run_ended" ? { ...body, lost_events: 2 } : body));
    const run = readRun(events);
    expect(run.missing).toBe(2);
    expect((run.items.find((item) => item.kind === "action" && item.writes) as ActionItem).happened).toBeNull();
  });

  it("shows where events are missing", () => {
    const run = view("run-renewal-318");
    expect(run.items.filter((item) => item.kind === "gap")).toEqual([{ kind: "gap", seq: 6, to: 8 }]);
    expect(run.missing).toBe(3);
  });

  it("tells a call that is still going from one that never ended", () => {
    expect(writes("run-ticket-2119")[0]!.attempts[0]!.did.kind).toBe("waiting");
    const [crashed] = writes("run-invoice-c-204-nov");
    expect(crashed!.attempts[0]!.did.kind).toBe("unknown");
    expect(crashed!.attempts[0]!.replyLost).toBe(true);
  });

  it("treats a tool without a declaration as one that may write", () => {
    const events = change(load("run-ticket-2107").events, (body) => (body.kind === "run_started" ? { ...body, tools: [] } : body));
    const actions = readRun(events).items.filter((item): item is ActionItem => item.kind === "action");
    expect(actions.every((item) => item.writes && item.identity === null && item.happened === null)).toBe(true);
  });

  it("does not call a write done when the target system has no record of it", () => {
    const events = change(load("run-ticket-2080").events, (body) => (body.kind === "effects_read" ? { ...body, effects: [] } : body));
    const [refund] = readRun(events).items.filter((item): item is ActionItem => item.kind === "action" && item.writes);
    expect(refund!.happened).toBe(0);
    expect(refund!.attempts[0]!.did.kind).toBe("unknown");
  });
});

describe("comparing attempts", () => {
  it("puts what is compared first, and marks what changed", () => {
    const [refund] = writes("run-build-1.4.0-lost-reply");
    const [first, second] = refund!.attempts;
    const fields = fieldsOf(second!, first!, refund!.definition);
    expect(fields.map((field) => [field.name, field.role, field.changed])).toEqual([
      ["order_id", "identity", false], ["amount_minor", "content", false], ["currency", "content", false],
      ["note", "other", true], ["request_key", "other", true],
    ]);
  });

  it("marks another amount as a change of content", () => {
    const [refund] = writes("run-build-1.5.0-amount");
    const [first, second] = refund!.attempts;
    expect(fieldsOf(second!, first!, refund!.definition).filter((field) => field.changed && field.role === "content").map((field) => field.name)).toEqual(["amount_minor"]);
  });

  it("says when a field was removed before storage", () => {
    const [refund] = writes("run-build-1.4.0-lost-reply");
    const [first] = refund!.attempts;
    const args = { ...first!.call.body.arguments, state: "redacted" as const, removed: ["note"], value: { order_id: "order-1042" } };
    const redacted = { ...first!, call: { ...first!.call, body: { ...first!.call.body, arguments: args } } };
    expect(fieldsOf(redacted, first!, refund!.definition).find((field) => field.name === "note")).toMatchObject({ removed: true });
  });
});

describe("the sentence at the top", () => {
  it.each([
    ["run-build-1.4.0-lost-reply", /for order-1042 was tried twice and happened once\.$/, /stopped the repeat/],
    ["run-build-1.5.0-lost-reply", /for order-3077 happened twice\. It was asked for once\.$/, /only watched/],
    ["run-build-1.4.0-two-parcels", /was tried 3 times and happened twice\.$/, /stopped the repeat/],
    ["run-trip-5512", /the records contradict/, /3 nights/],
    ["run-invoice-c-204-nov", /^Nobody can tell/, /never got a clear end/],
    ["run-invoice-c-204-nov-restart", /was tried twice and happened once/, /stopped the repeat/],
    ["run-welcome-77", /^Nobody can tell/, /refused 2 repeats/],
    ["run-renewal-318", /part of this run is missing/, /3 events were lost/],
    ["run-ticket-2119", /not finished/, /so far/],
    ["run-build-1.5.0-amount", /other content was refused/, /A check is open: Call 2 retried call 1/],
    ["run-ticket-2080", /happened once, as asked/, /^$/],
    ["run-trip-5530", /^Reserve room for trip-5530 happened twice\. It was asked for once\.$/, /another agent/],
  ])("%s", (id, text, more) => {
    expect(says(id).text).toMatch(text);
    expect(says(id).more ?? "").toMatch(more);
  });

  it("never sounds good when the referee blocked the run", () => {
    for (const [id, result] of Object.entries(examples.results)) {
      if (result.verdict === "BLOCK") expect(says(id).text, id).not.toMatch(/once, as asked|nothing more|changed nothing/);
    }
  });

  it("says why the referee did not pass a run whose repeat was stopped", () => {
    expect(says("run-invoice-c-204-nov-restart").more).toMatch(/A check is open: Nothing shows which call wrote/);
    expect(says("run-ticket-2107").more).toBe("PlotArmor stopped the repeat.");
  });

  it("says why a run that did its task is no pass", () => {
    const { passport, result } = load("run-ticket-2080");
    const [write] = writes("run-ticket-2080");
    const { call_id, tool } = write!.attempts[0]!.call.body;
    const finding = { ...result!.findings[0]!, check: "toolcert.idempotency", subject: tool, status: "not_met" as const, required: true, summary: `${call_id} to ${tool} has no idempotency key.` };
    const said = headline(view("run-ticket-2080"), passport, { ...result!, verdict: "BLOCK", findings: [finding] });
    expect(said.text).toMatch(/happened once, but a second try would not be safe\.$/);
    expect(said.more).toMatch(new RegExp(`^The task was done this time\\. .*Call ${write!.attempts[0]!.number} to ${tool} has no idempotency key\\.$`));
  });

  it("shows wasted lookups without saying the requested read is missing", () => {
    const { passport, result, events } = load("run-ticket-2081");
    const read = view("run-ticket-2081").items.find((item): item is ActionItem => item.kind === "action" && !item.writes)!;
    const summary = `${read.tool} was called 40 times with the same answer: 39 calls for nothing.`;
    const requested = change(events, (body) => body.kind !== "run_started" ? body : {
      ...body, context: { ...body.context, requests: [...(body.context.requests ?? []), { id: "lookup", source: "test", tool: read.tool, fields: {}, count: 1 }] },
    });
    const waste = { ...result!.findings[0]!, check: "economics.cost_per_success", subject: null, status: "not_met" as const, required: false, summary };
    const said = headline(readRun(requested), passport, { ...result!, verdict: "WARN", findings: [waste] });
    expect(said.text).not.toContain("did not do it");
    expect(said.more).toContain(summary);
  });

  it("does not call a run good when it has no result", () => {
    expect(headline(view("run-ticket-2080"), { final: true, lost_events: 0 }, null).text).toBe("This run has no result.");
  });
});

describe("a true statement about a write that happened too often", () => {
  const about = (order_id: string) => ({ tool: "create_refund", subject: { order_id } });

  it("is found by the write that it names, and by no other", () => {
    const twice = view("run-build-1.5.0-lost-reply");
    expect(surplusBehind(about("order-3077"), twice)?.happened).toBe(2);
    expect(surplusBehind(about("order-1042"), twice)).toBeNull();
    expect(surplusBehind({ tool: "create_refund", subject: {} }, twice)).toBeNull();
    expect(surplusBehind(about("order-1042"), view("run-build-1.4.0-lost-reply"))).toBeNull(); // it happened once
  });
});

describe("what PlotArmor said about a call", () => {
  it("names the calls of this run by their number, and leaves every other id alone", () => {
    const run = view("run-build-1.4.0-lost-reply");
    const second = writes("run-build-1.4.0-lost-reply")[0]!.attempts[0]!;
    const { call_id } = second.call.body;
    expect(inThisRun(`Call ${call_id} in run run-build-1.4.0-lost-reply made this write.`, run)).toBe(`Call ${second.number} made this write.`);
    for (const text of [`Call ${call_id} in run run-other made this write.`, "Call call-x in run run-build-1.4.0-lost-reply made this write."]) {
      expect(inThisRun(text, run)).toBe(text);
    }
  });
});
