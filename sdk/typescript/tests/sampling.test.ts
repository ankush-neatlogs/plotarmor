// Receipts can be sampled. Events never are, and a run without receipts says so itself.
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";

import { Armor, type Event, isDue, type Run, type Sampling } from "../src/index.ts";
import { Desk, type Scenario } from "./desk.ts";
import { ask } from "./python.ts";

const folder = mkdtempSync(join(tmpdir(), "plotarmor-ts-"));
after(() => rmSync(folder, { recursive: true, force: true }));

const refund: Scenario = {
  name: "refund", expect: "PASS", says: "I refunded order-1.",
  steps: [
    { tool: "look_up", arguments: { order_id: "order-1" } },
    { tool: "create_refund", arguments: { order_id: "order-1", amount: 50, key: "key-1" }, how: "lost" },
    { tool: "create_refund", arguments: { order_id: "order-1", amount: 50, key: "key-1" } },
  ],
  requests: [{ tool: "create_refund", fields: { order_id: "order-1", amount: 50 } }],
};
const only = (scenario: Scenario, tool: string) => ({ ...scenario, steps: scenario.steps.filter((step) => step.tool === tool) });
const never: Sampling = { salt: "window-1", per_10000: 0, minimum: 1 };

async function record(receipts: Sampling | undefined, scenario = refund): Promise<{ run: Run; events: Event[] }> {
  const events: Event[] = [];
  const armor = new Armor({
    agent: { name: "desk-agent", version: "1" }, plane: "build", events: { append: (event) => void events.push(event) },
    ...(receipts ? { receipts } : {}),
  });
  return { run: await new Desk(armor, scenario).run(), events };
}

test("the same runs are due as in Python", () => {
  const rules = [
    { salt: "window-7", per_10000: 500, minimum: 10 }, { salt: "é", per_10000: 5_000, minimum: 1 },
    { salt: "w", per_10000: 0, minimum: 1 }, { salt: "w", per_10000: 10_000, minimum: 1 },
  ];
  const runs = Array.from({ length: 500 }, (_, i) => `run-${i}`);
  const { due } = ask<{ due: boolean[][] }>("values.py", [], { rules, runs });
  const ours = rules.map((rule) => runs.map((run) => isDue(rule, run)));
  assert.deepEqual(ours, due);
  assert.deepEqual(ours.map((row) => row.filter(Boolean).length).slice(2), [0, 500]);
});

test("a run that is sampled out keeps every event, and its end says that it has no receipts", async () => {
  const [all, none] = [await record(undefined), await record(never)];
  const kinds = (events: Event[]) => events.map(({ body }) => body.kind);
  assert.deepEqual(kinds(none.events), kinds(all.events));
  assert.equal(kinds(none.events).filter((kind) => kind === "tool_call" || kind === "tool_result").length, 6);
  const reason = (events: Event[]) => events.flatMap(({ body }) => (body.kind === "run_ended" ? [body.reason] : []))[0];
  assert.deepEqual([all.run.receipts?.status, reason(all.events)], ["due", ""]);
  assert.equal(none.run.receipts?.status, "sampled_out");
  assert.equal(reason(none.events), none.run.receipts?.reason);
  const { digests } = ask<{ digests: string[] }>("values.py", [], { rules: [never], runs: [] });
  assert.equal(
    reason(none.events),
    `receipts sampled out: 0 of 10000 runs are due by sampling rule ${digests[0]}, and this one is not, ` +
      "unless it is needed to reach the minimum of 1. All events are recorded",
  );
  assert.ok(!JSON.stringify(none.events).includes("window-1"), "the agent must not learn the salt");
});

test("a run that called a high risk tool is always due, also if a sub-agent did", async () => {
  const rule = { ...never, high_risk_tools: ["create_refund"] };
  assert.equal((await record(rule)).run.receipts?.status, "due");
  assert.equal((await record(rule, only(refund, "look_up"))).run.receipts?.status, "sampled_out");
  const steps = refund.steps.map((step) => ({ ...step, by: "sub-agent" as const }));
  const { run } = await record(rule, { ...refund, steps });
  assert.match(run.receipts!.reason, /create_refund is a high risk tool/);
});

test("Python finds the same runs due, and a missing receipt of one of them is no pass", async () => {
  const rule = { salt: "window-2", per_10000: 3_000, minimum: 1 };
  const high_risk_tools = ["look_up"]; // so that some runs are due for this reason
  const armor = new Armor({ agent: { name: "desk-agent", version: "1" }, plane: "build", events: folder, receipts: { ...rule, high_risk_tools } });
  const runs: Run[] = [];
  for (let i = 0; i < 24; i++) runs.push(await new Desk(armor, i % 8 ? only(refund, "create_refund") : refund).run());
  const due = runs.filter((run) => run.receipts!.status === "due").map((run) => run.id);
  assert.ok(due.length >= 3 && due.length < 24, String(due.length));
  type Report = { due: string[]; said: Record<string, string>; report: { run_ids: string[]; result: never; checks: { status: string }[] } };
  const given = { rule, high_risk_tools, runs: runs.map((run) => run.id) };
  const whole = ask<Report>("receipts.py", [folder], given);
  assert.deepEqual(whole.due.toSorted(), due.toSorted());
  for (const id of given.runs) assert.equal(whole.said[id]!.startsWith("receipts sampled out"), !due.includes(id));
  assert.deepEqual(new Set(whole.report.checks.map((check) => check.status)), new Set(["met"]));
  const short = ask<Report>("receipts.py", [folder], { ...given, forget: due[0] });
  assert.equal(short.report.checks.at(-1)?.status, "not_assessed");
});

test("a high risk tool that is not there is told once", async () => {
  const told: string[] = [];
  const armor = new Armor({
    agent: { name: "a", version: "1" }, events: { append() {} }, warn: (text) => told.push(text),
    receipts: { ...never, high_risk_tools: ["create_refnd"] },
  });
  for (let i = 0; i < 2; i++) await armor.run({}, () => {});
  assert.equal(told.length, 1);
  assert.match(told[0]!, /create_refnd/);
});

test("a rule that is not valid is refused while the program starts", () => {
  for (const wrong of [{ per_10000: 10_001 }, { per_10000: -1 }, { minimum: 0 }, { salt: "" }, { per_cent: 5 }]) {
    const receipts = { salt: "w", per_10000: 1, minimum: 1, ...wrong };
    assert.throws(() => new Armor({ agent: { name: "a", version: "1" }, events: { append() {} }, receipts }), TypeError);
  }
});
