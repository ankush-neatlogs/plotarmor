// A failure of the client never breaks the agent and is never hidden: the run cannot get a PASS.
import assert from "node:assert/strict";
import { AsyncLocalStorage } from "node:async_hooks";
import { spawnSync } from "node:child_process";
import fs, { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, afterEach, beforeEach, mock, test } from "node:test";

import { Armor, type ArmorSettings, type Event, EventFiles, type EventSink, type Run } from "../src/index.ts";
import { Desk, type Scenario, TOOLS } from "./desk.ts";
import { ask } from "./python.ts";

const refund = { tool: "create_refund", arguments: { order_id: "order-1", amount: 50, key: "key-1" } } as const;
const good: Scenario = {
  name: "good", expect: "PASS", says: "I refunded 50 for order-1.",
  steps: [{ tool: "look_up", arguments: { order_id: "order-1" } }, refund],
  requests: [{ tool: "create_refund", fields: { order_id: "order-1", amount: 50 } }],
};

type Verdict = { verdict: string; required: Record<string, string>; gaps: string[] } | null;
const verdicts = (ids: string[]) => ask<Verdict[]>("verdicts.py", [folder], ids);

const folder = mkdtempSync(join(tmpdir(), "plotarmor-ts-"));
after(() => rmSync(folder, { recursive: true, force: true }));

let told: string[] = [];
const unhandled: unknown[] = [];
process.on("unhandledRejection", (error) => unhandled.push(error));
beforeEach(() => void (told = []));
afterEach(async () => {
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(unhandled.splice(0), []);
});

function make(settings: Partial<ArmorSettings> = {}): Armor {
  return new Armor({
    agent: { name: "desk-agent", version: "1" }, events: folder, plane: "build", synthetic: true,
    warn: (text) => told.push(text), ...settings,
  });
}

/** Keeps events in memory, and fails when `fails` says so. */
class Memory implements EventSink {
  readonly events: Event[] = [];
  count = 0;
  readonly #fails: (count: number) => boolean;
  constructor(fails: (count: number) => boolean = () => false) {
    this.#fails = fails;
  }
  append(event: Event): void {
    if (this.#fails(++this.count)) throw Object.assign(new Error("private text"), { code: "ENOSPC" });
    this.events.push(event);
  }
  bodies(): Event["body"][] {
    return this.events.map((event) => event.body);
  }
}

class Failing extends EventFiles {
  count = 0;
  readonly fails: (count: number) => boolean;
  constructor(fails: (count: number) => boolean) {
    super(folder);
    this.fails = fails;
  }
  override append(event: Event): void {
    if (this.fails(++this.count)) throw Object.assign(new Error("private text"), { code: "ENOSPC" });
    super.append(event);
  }
}

test("whichever event is lost, the agent works on and the run gets no PASS", async (t) => {
  const whole = new Failing(() => false);
  const first = (await new Desk(make({ events: whole }), good).run()).id;
  assert.ok(whole.count >= 11);
  const ids: string[] = [];
  const cases: string[] = [];
  for (const [what, fails] of [
    ["only", (n: number) => (count: number) => count === n],
    ["everything from", (n: number) => (count: number) => count >= n],
    ["two from", (n: number) => (count: number) => count === n || count === n + 1],
  ] as const) {
    for (let n = 1; n <= whole.count; n++) {
      told = [];
      const desk = new Desk(make({ events: new Failing(fails(n)) }), good);
      const run = await desk.run();
      assert.equal(desk.refunds.length, 1);
      // The start is tried again, so it may be there after all.
      if (!(n === 1 && what === "only")) assert.ok(run.lostEvents > 0, `${what} ${n}`);
      // It says that there can be no PASS if and only if that is so.
      assert.equal(told.filter((text) => text.includes("cannot get a PASS")).length, run.lostEvents > 0 ? 1 : 0);
      assert.equal(told.filter((text) => text.includes("tries again")).length, n === 1 ? 1 : 0);
      assert.ok(!told.join().includes("private text"));
      if (what === "only" && n === 1) [assert.equal(run.lostEvents, 0), ids.unshift(run.id)];
      else [ids.push(run.id), cases.push(`${what} ${n}`)];
    }
  }
  const [ok, retried, ...others] = verdicts([first, ...ids]);
  assert.deepEqual([ok?.verdict, retried?.verdict], ["PASS", "PASS"]);
  for (const [i, found] of others.entries()) {
    await t.test(cases[i], () => {
      if (found === null) return; // nothing was stored, so nothing is claimed
      assert.equal(found.verdict, "BLOCK");
      assert.equal(found.required["outcome.requested_effects"], "not_assessed");
      assert.ok(!Object.values(found.required).includes("not_met"), "nothing is known to be wrong either");
    });
  }
  assert.ok(others.some((found) => found === null) && others.some((found) => found !== null));
});

test("half a line is taken back, so the rest of the run can be read", async () => {
  const write = fs.writeSync;
  let count = 0;
  mock.method(fs, "writeSync", (file: number, data: Buffer) => {
    if (++count !== 4) return write(file, data);
    write(file, data.subarray(0, 20));
    throw Object.assign(new Error("no space left"), { code: "ENOSPC" });
  });
  syncBuiltinESMExports();
  let run: Run;
  try {
    run = await new Desk(make(), good).run();
  } finally {
    mock.restoreAll();
    syncBuiltinESMExports();
  }
  assert.equal(run.lostEvents, 1);
  const [found] = verdicts([run.id]);
  assert.equal(found?.required["outcome.requested_effects"], "not_assessed");
});

test("an async sink is refused, and its failure does not end the program", async () => {
  const sink = { append: (async () => { throw new Error("no"); }) as never };
  const run = await new Desk(make({ events: sink }), good).run();
  assert.ok(run.lostEvents > 0);
  assert.match(told[0]!, /must not be async/);
});

test("a logger that fails does not stop the agent, also if it is async", async () => {
  for (const warn of [() => { throw new Error("no"); }, async () => { throw new Error("no"); }]) {
    const armor = make({ events: new Memory(() => true), warn });
    assert.equal((await new Desk(armor, good).run()).lostEvents > 0, true);
  }
});

test("a result that throws when somebody looks at it reaches the agent", async () => {
  const strict = new Proxy({ id: 1 }, {
    get(target, name) {
      if (!(name in target)) throw new Error("there is no such field");
      return Reflect.get(target, name);
    },
  });
  const { proxy: revoked, revoke } = Proxy.revocable({}, {});
  revoke();
  const same: Record<string, unknown> = {};
  let many: unknown = same;
  for (let i = 0; i < 40; i++) many = { a: many, b: many }; // 2^40 places, and 41 objects
  const results = [
    strict, revoked, many, { get [Symbol.toStringTag]() { throw new Error("no"); } },
    new Proxy({}, { has() { throw new Error("no"); } }), { get then() { throw new Error("no"); } }, new Date(NaN),
  ];
  for (const [i, result] of results.entries()) {
    const sink = new Memory();
    const armor = make({ events: sink });
    const tool = armor.tool({ name: "t", side_effect: "write", effect_id_field: "id", input_schema: { type: "object" } }, (_: unknown) => result);
    await armor.run({}, (run) => {
      assert.ok(tool({ sent: result }) === result, String(i));
      assert.equal(run.lostEvents, 0, String(i));
    });
    assert.deepEqual(sink.bodies().map((body) => body.kind), ["run_started", "tool_call", "tool_result", "run_ended", "effects_read"]);
  }
});

test("a value that was sent stays out of every record of its error", async () => {
  const secret = "synthetic-7391";
  const fail = (more: object = {}) => Object.assign(new Error(`no login with ${secret}`), more);
  type Sent = { password?: string; card?: string; body?: string };
  const tools: [string, (sent: Sent, options?: object) => unknown, Sent, object?][] = [
    ["taken out", (sent) => { delete sent.password; throw fail(); }, { password: secret }],
    ["taken out, async", async (sent) => { delete sent.password; await 1; throw fail(); }, { password: secret }],
    ["redacted and taken out", (sent) => { delete sent.card; throw fail(); }, { card: secret }],
    ["the name", () => { throw fail({ name: `Bad ${secret}` }); }, { password: secret }],
    ["the code", () => { throw fail({ code: secret }); }, { password: secret }],
    ["text with NaN", (sent) => { sent.body = ""; throw fail(); }, { body: `{"password": "${secret}", "score": NaN}` }],
    ["second argument", () => { throw fail(); }, {}, { password: secret }],
    ["second argument, a class", () => { throw fail(); }, {}, new (class { password = secret; })()],
    ["second argument, a function", () => { throw fail(); }, {}, Object.assign(() => {}, { password: secret })],
    ["second argument, a function in it", () => { throw fail(); }, {}, { fetch: Object.assign(async () => {}, { auth: { token: secret } }) }],
    ["second argument, a class itself", () => { throw fail(); }, {}, class { static password = secret; }],
    ["second argument, a hidden field", () => { throw fail(); }, {}, Object.defineProperty({}, "password", { value: secret })],
    ["second argument, headers", () => { throw fail(); }, {}, { headers: new Headers({ authorization: secret }) }],
  ];
  for (const [what, execute, sent, options] of tools) {
    const sink = new Memory();
    const armor = make({ events: sink });
    const tool = armor.tool({ name: "login", redact: "card", input_schema: { type: "object" } }, execute);
    await assert.rejects(armor.run({}, async () => tool(sent, options)), /no login/);
    assert.equal(sink.bodies().filter((body) => body.kind === "tool_result").length, 1);
    assert.ok(!(JSON.stringify(sink.events) + told.join()).includes(secret), what);
  }
});

test("the options of a framework do not cost an error its text", async () => {
  const sink = new Memory();
  const armor = make({ events: sink });
  const tool = armor.tool({ name: "t", input_schema: { type: "object" } }, (_: object, _options: object) => { throw new Error("the card was declined"); });
  const options = {
    abortSignal: AbortSignal.timeout(60_000), toolCallId: "call-1", messages: [{ role: "user", content: "hello" }], log: console.log,
    onStep() {}, old: function () {}, kind: class { static create() {} }, at: new Date(), size: Buffer.alloc(10),
  };
  await armor.run({}, () => assert.throws(() => tool({}, options)));
  assert.equal(sink.bodies().flatMap((body) => (body.kind === "tool_result" ? [body.error?.message] : []))[0], "the card was declined");
});

test("a request for a tool that is not wrapped yet is stored without its fields", async () => {
  const sink = new Memory();
  await make({ events: sink }).run({ requests: [{ tool: "later", fields: { card: "visa 4242" } }] }, () => {});
  assert.ok(!JSON.stringify(sink.events).includes("visa")); // not the digits: a random run id can have them
  assert.match(told.join(), /requests for later are recorded without their fields/);
  told = [];
  // Another agent of the project has it, so its fields are known. The one of another project says nothing.
  const settings = { name: "mail", redact: "card", input_schema: { type: "object" } };
  make({ project: "elsewhere" }).tool({ ...settings, redact: [] }, () => 1);
  make().tool(settings, () => 1);
  await make({ events: sink }).run({ requests: [{ tool: "mail", fields: { card: "visa 4242", to: "ana" } }] }, () => {});
  assert.deepEqual(told, []);
  assert.ok(!JSON.stringify(sink.events).includes("visa"));
  assert.ok(JSON.stringify(sink.events).includes("ana"));
});

test("a folder that cannot be used does not stop the agent", async () => {
  const run = await new Desk(make({ events: "/dev/null/no" }), good).run();
  assert.ok(run.lostEvents > 0);
  assert.deepEqual(told.map((text) => /tries again|cannot get a PASS/.exec(text)?.[0]), ["tries again", "cannot get a PASS"]);
});

test("wrong settings of a run are told and counted, and the agent runs", async () => {
  for (const wrong of [
    { task_id: "  " }, { task_id: 7 }, { requests: "x" }, { get read_back() { throw new Error("no"); } },
    { requests: [{ tool: "create_refund" }] },
    { requests: [{ tool: "create_refund", fields: { amount: 1n } }] },
    { requests: [{ tool: "a", fields: {}, id: "1" }, { tool: "a", fields: {}, id: "1" }] },
  ]) {
    const sink = new Memory();
    let lost = 0;
    const answer = await make({ events: sink }).run(wrong as never, (run) => {
      lost = run.lostEvents;
      return 7;
    });
    assert.deepEqual([answer, lost], [7, 1]);
    assert.partialDeepStrictEqual(sink.bodies().find((body) => body.kind === "run_ended"), { lost_events: 1 });
  }
  for (const none of [undefined, null]) assert.equal(await make({ events: new Memory() }).run(none as undefined, () => 7), 7);
});

test("the agent gets what the tool gives: the same object, the same error, `this` and further arguments", async () => {
  const armor = make({ events: new Memory() });
  const settings = { name: "x", version: "1", side_effect: "read", input_schema: { type: "object" } } as const;
  const answer = { secret: "s", self: null as unknown, big: 1n };
  answer.self = answer;
  const problem = new RangeError("no");
  class Shop {
    owner = "ana";
    get = armor.tool(settings, function (this: Shop, _: object, ...more: unknown[]) {
      return [this.owner, ...more, answer];
    });
  }
  const fails = armor.tool({ ...settings, name: "fails" }, () => { throw problem; });
  const rejects = armor.tool({ ...settings, name: "rejects" }, async () => { throw problem; });
  const nothing = armor.tool({ ...settings, name: "nothing" }, (_?: unknown) => undefined);
  await armor.run({}, async () => {
    const got = new Shop().get({}, 1, 2) as unknown[];
    assert.deepEqual(got.slice(0, 3), ["ana", 1, 2]);
    assert.equal(got[3], answer);
    assert.throws(() => fails(), (error) => error === problem);
    await assert.rejects(rejects(), (error) => error === problem);
    const bad = { get x() { throw new Error("no"); } };
    for (const value of [undefined, null, 1n, bad, Symbol(), new Proxy({}, { ownKeys() { throw new Error("no"); } })]) {
      assert.equal(nothing(value), undefined);
    }
  });
});

test("an object with `then`, such as a query, runs once", async () => {
  const armor = make({ events: new Memory() });
  let runs = 0;
  const query = armor.tool({ name: "query", side_effect: "write", input_schema: { type: "object" } }, () => ({
    then: (done: (value: number) => void) => done(++runs),
  }));
  await armor.run({}, async () => assert.equal(await (query as () => unknown)(), 1));
  assert.equal(runs, 1);
});

test("a result that comes in parts is passed on, and its call has not ended", async () => {
  const sink = new Memory();
  const armor = make({ events: sink });
  const parts = armor.tool({ name: "parts", input_schema: { type: "object" } }, async function* () { yield 1; });
  await armor.run({}, async () => {
    for await (const part of parts()) assert.equal(part, 1);
  });
  assert.deepEqual(sink.bodies().map((body) => body.kind), ["run_started", "tool_call", "run_ended", "effects_read"]);
});

test("a call that nobody waited for costs the run its PASS, also if its late answer is lost", async () => {
  const ids: string[] = [];
  for (const [i, lose] of [false, true].entries()) {
    let release = () => {};
    const gate = new Promise<void>((resolve) => (release = resolve));
    let late = false;
    const armor = make({ events: new Failing(() => late && lose) });
    const made = { refund_id: "refund-1", order_id: "order-1", amount: 50, key: "key-1" };
    const refunds: object[] = [];
    const slow = armor.tool({ ...TOOLS.create_refund, timeout_ms: 20, read_back: () => refunds }, async (_: object) => {
      refunds.push(made);
      await gate;
      return made;
    });
    let answer: Promise<unknown> | undefined;
    let mine: Run | undefined;
    await armor.run({ requests: good.requests! }, (run) => {
      mine = run;
      answer = slow(refund.arguments);
      run.final(good.says);
    });
    late = true;
    release();
    assert.equal(await answer, made);
    assert.equal(mine!.lostEvents, i);
    ids.push(mine!.id);
  }
  for (const found of verdicts(ids)) assert.equal(found?.verdict, "BLOCK", JSON.stringify(found));
});

test("two runs with one id are not mixed", async () => {
  const run_id = "run-of-the-same-name";
  const first = await make().run({ run_id }, () => readFileSync(new EventFiles(folder).path(run_id), "utf8"));
  let lost = 0;
  await make().run({ run_id }, (run) => {
    run.message("another run");
    lost = run.lostEvents;
  });
  assert.equal(lost, 1);
  assert.match(told.join(), /another run already has this id/);
  const stored = readFileSync(new EventFiles(folder).path(run_id), "utf8");
  assert.ok(stored.startsWith(first) && !stored.includes("another run"));
});

test("a read-back that hangs is given up, and is no proof", async () => {
  const armor = make({ read_timeout_ms: 30 });
  const send = armor.tool(
    { ...TOOLS.create_refund, read_back: () => new Promise<never>(() => {}) }, (_: object) => ({ refund_id: "refund-1" }),
  );
  let mine: Run | undefined;
  await armor.run({ requests: good.requests! }, (run) => {
    mine = run;
    send(refund.arguments);
    run.final(good.says);
  });
  assert.equal(verdicts([mine!.id])[0]?.required["outcome.requested_effects"], "not_assessed");
  assert.match(told.join(), /could not read back create_refund/);
});

test("a call is on disk before the tool runs, also if the program is killed in it", () => {
  const run_id = "run-that-was-killed";
  const program = `
    import { Armor } from ${JSON.stringify(new URL("../src/index.ts", import.meta.url).href)};
    const armor = new Armor({ agent: { name: "desk-agent", version: "1" }, events: ${JSON.stringify(folder)} });
    const kill = armor.tool(${JSON.stringify(TOOLS.create_refund)}, () => process.kill(process.pid, "SIGKILL"));
    await armor.run({ run_id: "${run_id}" }, () => kill({ order_id: "order-1", amount: 50 }));
  `;
  const done = spawnSync(process.execPath, ["--input-type=module", "--eval", program], { encoding: "utf8" });
  assert.equal(done.signal, "SIGKILL", done.stderr);
  const kinds = readFileSync(new EventFiles(folder).path(run_id), "utf8").trimEnd().split("\n").map((line) => JSON.parse(line).body.kind);
  assert.deepEqual(kinds, ["run_started", "tool_call"]);
  const [found] = verdicts([run_id]);
  assert.equal(found?.verdict, "BLOCK");
  assert.match(found!.gaps.join(), /has not ended/);
});

test("a call outside a run is recorded as a run of its own", async () => {
  const sink = new Memory();
  const armor = make({ events: sink });
  const look = armor.tool(TOOLS.look_up, async (_: object) => 1);
  let later = async (): Promise<unknown> => null;
  await armor.run({}, () => {
    const here = armor.tool({ ...TOOLS.look_up, name: "after" }, () => 1);
    later = async () => here();
  });
  await look({ order_id: "order-1" });
  await later();
  assert.equal(told.length, 2);
  const runs = Map.groupBy(sink.events, (event) => event.run_id);
  assert.deepEqual([...runs.values()].slice(1).map((events) => events.map((event) => event.body.kind)), [
    ["run_started", "tool_call", "tool_result", "run_ended"],
    ["run_started", "tool_call", "tool_result", "run_ended"],
  ]);
});

test("a wrapped tool that read_back uses is no call of the agent", async () => {
  const sink = new Memory();
  const armor = make({ events: sink });
  const list = armor.tool({ ...TOOLS.look_up, name: "list" }, () => []);
  const send = armor.tool({ ...TOOLS.create_refund, read_back: () => list() }, (_: object) => ({ refund_id: "refund-1" }));
  await armor.run({ run_id: "run-1" }, async (run) => {
    send(refund.arguments);
    await run.readEffects();
  });
  const called = sink.events.flatMap(({ run_id, body }) => (run_id === "run-1" && body.kind === "tool_call" ? [body.tool] : []));
  assert.deepEqual(called, ["create_refund"]);
});

const seenIn = (sink: Memory) => sink.events.flatMap(({ body, seq, run_id }) => (body.kind === "effects_read" ? [{ seen: body.seen, seq, run_id }] : []));

test("a reading names what was on record before it looked, and not what came after", async () => {
  const sink = new Memory();
  const armor = make({ events: sink, plane: "production" });
  const find = async () => {
    await inRun(() => armor.run({ run_id: "late" }, () => look({ order_id: "order-2" })));
    return [];
  };
  const look = armor.tool(TOOLS.look_up, (_: object) => 1);
  const send = armor.tool({ ...TOOLS.create_refund, read_back: find }, (_: object) => ({ refund_id: "refund-1" }));
  let inRun!: <T>(work: () => T) => T;
  await armor.run({ run_id: "first" }, async (run) => {
    await armor.run({ run_id: "child" }, () => armor.run({ run_id: "grandchild" }, () => send(refund.arguments)));
    inRun = AsyncLocalStorage.snapshot();
    await run.readEffects();
    run.final("done");
  });
  const [reading] = seenIn(sink);
  const last = (id: string) => sink.events.filter((event) => event.run_id === id).at(-1)!.seq;
  // The first run had its start and one delegation. The second delegation came while it read.
  assert.deepEqual(reading, { run_id: "first", seq: 4, seen: { first: 2, child: last("child"), grandchild: last("grandchild") } });
});

test("a reading does not name a sub-agent that nobody can find from the first run", async () => {
  // The delegation is the second event. Without it, the runs below have no parent on record.
  const sink = new Memory((count) => count === 2);
  const armor = make({ events: sink, plane: "production" });
  const send = armor.tool({ ...TOOLS.create_refund, read_back: () => [] }, (_: object) => ({ refund_id: "refund-1" }));
  await armor.run({ run_id: "first" }, async (run) => {
    await armor.run({ run_id: "child" }, () => armor.run({ run_id: "grandchild" }, () => send(refund.arguments)));
    await run.readEffects();
    assert.equal(run.lostEvents, 1);
  });
  assert.deepEqual(seenIn(sink).map(({ seen }) => seen), [{ first: 1 }]);
});
