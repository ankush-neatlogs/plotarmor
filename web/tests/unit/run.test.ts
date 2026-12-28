import { describe, expect, it } from "vitest";
import { examples } from "../../mock/api.ts";
import type { Event } from "../../src/api/types.ts";
import { fieldsOf, headline, readRun, type ActionItem } from "../../src/lib/run.ts";

const load = (id: string) => ({
  events: examples.events[id]!,
  result: examples.results[id] ?? null,
  passport: examples.passports.find((item) => item.run_id === id)!,
});
const view = (id: string) => readRun(load(id).events, load(id).result);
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
    expect(refund!.status).toBe("not_met");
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
    ["run-build-1.5.0-amount", /other content was refused/, /A check is open: call-2 retried call-1/],
    ["run-ticket-2080", /happened once, as asked/, /^$/],
    ["run-trip-5530", /^Send email was asked for, and this run did not do it/, /another agent/],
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

  it("does not call a run good when it has no result", () => {
    expect(headline(view("run-ticket-2080"), { final: true, lost_events: 0 }, null).text).toBe("This run has no result.");
  });
});
