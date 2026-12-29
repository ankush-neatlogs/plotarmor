// The proof of this package: a run that was recorded in TypeScript gets the same verdict from Python,
// for the same reasons, as the same run recorded in Python. And both records hold the same events.
import assert from "node:assert/strict";
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";

import { canonical } from "../src/canonical.ts";
import { Armor, type Event, EventFiles } from "../src/index.ts";
import { Desk, type Scenario, TOOLS } from "./desk.ts";
import { ask } from "./python.ts";

const asked = [{ tool: "create_refund", fields: { order_id: "order-1", amount: 50 } }];
const look = { tool: "look_up", arguments: { order_id: "order-1" } } as const;
const refund = { tool: "create_refund", arguments: { order_id: "order-1", amount: 50, key: "key-1" } } as const;
const again = { ...refund, arguments: { ...refund.arguments, key: "key-2" } } as const;
const plain = { ...refund, arguments: { order_id: "order-1", amount: 50 } } as const;
const NO_KEY = { key_argument: null, idempotency: "none" } as const;
const GOOD = "I refunded 50 for order-1.";
const ticket = { requests: asked, says: GOOD, task_id: "ticket-1" };
const old = (amount: number) => [{ refund_id: "refund-0", order_id: "order-1", amount }];

const SCENARIOS: Scenario[] = [
  { name: "one refund", expect: "PASS", steps: [look, refund], ...ticket },
  { name: "a retry with the same key", expect: "PASS", steps: [look, { ...refund, how: "lost" }, refund], ...ticket },
  { name: "a retry with another key", expect: "BLOCK", steps: [look, { ...refund, how: "lost" }, again], ...ticket },
  { name: "a retry without a key", expect: "BLOCK", steps: [{ ...plain, how: "lost" }, plain], ...ticket, tool: NO_KEY },
  { name: "one refund without a key", expect: "BLOCK", steps: [plain], ...ticket, tool: NO_KEY },
  { name: "nobody asked", expect: "BLOCK", steps: [refund], says: GOOD },
  { name: "it says more than it did", expect: "BLOCK", steps: [refund], ...ticket, says: "I refunded 60 for order-1." },
  { name: "a declined card and a second try", expect: "PASS", steps: [{ ...refund, how: "declined" }, refund], ...ticket },
  { name: "the refund of a sub-agent", expect: "PASS", steps: [look, { ...refund, by: "sub-agent" }], ...ticket },
  { name: "production", expect: "PASS", steps: [look, refund], ...ticket, plane: "production" },
  { name: "production, and a lost answer without a key", expect: "BLOCK", steps: [{ ...plain, how: "lost" }, plain], ...ticket, tool: NO_KEY, plane: "production" },
  { name: "an old refund of other work", expect: "PASS", steps: [refund], says: GOOD, requests: asked, there: old(20) },
  { name: "an old refund that may be of this task", expect: "BLOCK", steps: [refund], ...ticket, there: old(50) },
  { name: "a redacted note", expect: "BLOCK", steps: [{ ...refund, arguments: { ...refund.arguments, note: "private" } }], ...ticket },
  { name: "nothing can read back", expect: "BLOCK", steps: [refund], ...ticket, read_back: false },
  { name: "the read-back fails", expect: "BLOCK", steps: [refund], ...ticket, after: "blind" },
  { name: "wrong arguments", expect: "BLOCK", steps: [{ ...refund, arguments: { ...refund.arguments, amount: "50" } as never }], ...ticket },
];

// A tool that is wrapped again inside the run, for a fresh fake system. The first system holds the refund
// of an earlier run, which looks just like the one that was asked for.
const like = [{ refund_id: "refund-1", order_id: "order-1", amount: 50, key: "key-1" }];
for (const plane of ["build", "production"] as const) {
  const fresh = { ...ticket, there: like, plane };
  SCENARIOS.push(
    { name: `${plane}: wrapped again, one refund`, expect: "PASS", steps: [{ ...refund, again: {} }], ...fresh },
    { name: `${plane}: wrapped again, two refunds`, expect: "BLOCK", steps: [{ ...refund, again: {} }, { ...again, how: "lost" }], ...fresh },
    { name: `${plane}: wrapped again by a sub-agent`, expect: "BLOCK", steps: [{ ...refund, by: "sub-agent", again: {} }, { ...again, by: "sub-agent" }], ...fresh },
    { name: `${plane}: both were called`, expect: "BLOCK", steps: [refund, { ...again, again: {} }], ...ticket, plane },
    {
      name: `${plane}: the look before the run was in the other system`, expect: "BLOCK", says: GOOD, requests: asked, plane, tool: NO_KEY,
      steps: [{ ...plain, again: { there: old(50) } }],
    },
  );
}

// Somebody makes a call while the agent reads back, after the ledger was read. The answer of the ledger does
// not hold what that call wrote, and every clock says that the call came before the reading was recorded.
const same = { ...refund, by: "sub-agent" } as const; // with the key of the first refund, so nothing is written
const reading = { ...ticket, steps: [refund], plane: "production" } as const;
SCENARIOS.push(
  { name: "a sub-agent refunds again during the reading", expect: "BLOCK", ...reading, steps: [refund], while_reading: { ...again, by: "sub-agent", last: true } },
  { name: "the agent itself refunds again during the reading", expect: "BLOCK", ...reading, steps: [refund], while_reading: { ...again, last: true } },
  { name: "a second refund during the reading, which is read again", expect: "BLOCK", ...reading, steps: [refund], while_reading: { ...again, by: "sub-agent" } },
  { name: "a repeat with the same key during the reading", expect: "BLOCK", ...reading, steps: [refund], while_reading: { ...same, last: true } },
  { name: "a repeat with the same key during the reading, which is read again", expect: "PASS", ...reading, steps: [refund], while_reading: same },
  { name: "a sub-agent looks something up during the reading", expect: "PASS", ...reading, steps: [refund], while_reading: { ...look, by: "sub-agent", last: true } },
);

type Judged = { verdict: string; answers: [string, string | null, string, boolean, string, string][]; events: Event[] };

const folder = mkdtempSync(join(tmpdir(), "plotarmor-ts-"));
after(() => rmSync(folder, { recursive: true, force: true }));

/** Ids by their order, and no times: that is all that may differ between two records of one run. */
function comparable(events: readonly Event[]): unknown {
  const names = new Map<string, string>();
  const named = (id: string) => {
    if (!names.has(id)) names.set(id, `id ${names.size}`);
    return names.get(id)!;
  };
  return JSON.parse(JSON.stringify(events), (key, value: unknown) => {
    if (key === "at_ms" || key === "duration_ms") return typeof value;
    if (key === "seen" && value) return Object.fromEntries(Object.entries(value).map(([id, last]) => [named(id), last]));
    return typeof value === "string" && /^(run|call|message|usage)-[0-9a-f]{16,}$/.test(value) ? named(value) : value;
  });
}

/** Records with a clock that stands still. Then it takes the help of the client away too, which gives two runs
 *  different times: every event has the same millisecond, as with a recorder that only reads the clock. */
async function standingStill(record: () => Promise<string[]>): Promise<string[]> {
  const real = Date.now;
  const now = real();
  Date.now = () => now;
  try {
    const runs = await record();
    for (const file of readdirSync(join(folder, "events"))) {
      const path = join(folder, "events", file);
      const lines = readFileSync(path, "utf8").trimEnd().split("\n").map((line) => JSON.parse(line) as Event);
      if (runs.includes(lines[0]!.run_id) || runs.includes(rootOf(lines[0]!))) {
        writeFileSync(path, lines.map((event) => `${canonical({ ...event, at_ms: now })}\n`).join(""));
      }
    }
    return runs;
  } finally {
    Date.now = real;
  }
}

const rootOf = (start: Event) => (start.body.kind === "run_started" ? start.body.context.root_run_id : null) ?? "";

async function recordAll(): Promise<string[]> {
  const ids: string[] = [];
  for (const scenario of SCENARIOS) {
    const armor = new Armor({
      agent: { name: "desk-agent", version: "1" }, events: folder, synthetic: true, plane: scenario.plane ?? "build", warn: () => {},
    });
    const run = await new Desk(armor, scenario).run();
    assert.equal(run.lostEvents, 0);
    ids.push(run.id);
  }
  return ids;
}

for (const [clock, record] of [["", recordAll], [", with a clock that stands still", () => standingStill(recordAll)]] as const)
test(`recorded in TypeScript, checked with Python: the same verdict as for a run recorded in Python${clock}`, async (t) => {
  const ids = await record();
  const given = SCENARIOS.map((scenario, i) => ({ ...scenario, run_id: ids[i]! }));
  const answers = ask<{ typescript: Judged; python: Judged }[]>("judge.py", [folder], { scenarios: given, tools: TOOLS });
  for (const [i, scenario] of given.entries()) {
    await t.test(scenario.name, () => {
      const { typescript, python } = answers[i]!;
      assert.equal(typescript.verdict, python.verdict);
      assert.deepEqual(typescript.answers, python.answers);
      assert.equal(typescript.verdict, scenario.expect, JSON.stringify(typescript.answers.filter(([, , status]) => status !== "met")));
      assert.deepEqual(comparable(typescript.events), comparable(python.events));
    });
  }
  await t.test("each stored line is what Python would have written", () => {
    const files = new EventFiles(folder);
    for (const [i, { run_id }] of given.entries()) {
      const lines = readFileSync(files.path(run_id), "utf8").trimEnd().split("\n");
      const own = answers[i]!.typescript.events.filter((event) => event.run_id === run_id);
      assert.deepEqual(lines.map((line) => JSON.parse(line)), own);
    }
  });
});
