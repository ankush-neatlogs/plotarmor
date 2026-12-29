// What the owner says about the agent is in the record of every run, and never the prompt itself.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";

import { sha256 } from "../src/canonical.ts";
import { type Agent, Armor, currentRun, type Event, EventFiles } from "../src/index.ts";
import { TOOLS } from "./desk.ts";
import { ask } from "./python.ts";

const folder = mkdtempSync(join(tmpdir(), "plotarmor-ts-"));
after(() => rmSync(folder, { recursive: true, force: true }));

const agent: Agent = {
  name: "desk-agent", version: "1.4.0", model: "scripted-1", provider: "none",
  prompt: "You are a synthetic refund agent. é", config: { temperature: 0, tools: ["create_refund"] },
};
const read = (path: string): Event[] => readFileSync(path, "utf8").trimEnd().split("\n").map((line) => JSON.parse(line));
const start = (event: Event | undefined) => (event?.body.kind === "run_started" ? event.body : assert.fail());

test("every run, sub-agent and call outside a run carries the agent, the scope and the plane", async () => {
  const events: Event[] = [];
  const settings = {
    events: { append: (event: Event) => void events.push(event) }, organization: "org-1", project: "project-1",
    certificate_id: "certificate-1", synthetic: true, plane: "build", warn: () => {},
  } as const;
  const armor = new Armor({ agent, ...settings });
  const helper = new Armor({ agent: { name: "mail-agent", version: "2" }, ...settings });
  const look = armor.tool(TOOLS.look_up, (_: object) => currentRun()?.id);
  await armor.run({ task_id: "ticket-1", requests: [{ tool: "look_up", fields: { order_id: "order-1" } }] }, async (outer) => {
    assert.equal(look({ order_id: "order-1" }), outer.id);
    await helper.run({}, async (inner) => {
      assert.notEqual(inner.id, outer.id);
      await helper.run({}, (last) => assert.equal(last.context.root_run_id, outer.id));
    });
    assert.equal(currentRun(), outer);
  });
  assert.equal(currentRun(), null);
  look({ order_id: "order-2" });
  const starts = events.filter((event) => event.seq === 1).map((event) => start(event).context);
  assert.deepEqual(starts.map(({ agent }) => agent.name), ["desk-agent", "mail-agent", "mail-agent", "desk-agent"]);
  for (const context of starts) {
    assert.partialDeepStrictEqual(context, {
      org_id: "org-1", project_id: "project-1", plane: "build", mode: "observe", certificate_id: "certificate-1", synthetic: true,
    });
  }
  assert.deepEqual(starts.map(({ task_id }) => task_id), ["ticket-1", "ticket-1", "ticket-1", null]);
  assert.deepEqual(starts[2]!.requests, starts[0]!.requests);
  assert.deepEqual(starts.map(({ parent_run_id }) => parent_run_id), [null, starts[0]!.run_id, starts[1]!.run_id, null]);
  assert.deepEqual(
    events.flatMap(({ body }) => (body.kind === "delegation" ? [body.child_run_id] : [])), [starts[1]!.run_id, starts[2]!.run_id],
  );
  // Between two runs only the time says what came first, also if all of it took less than a millisecond.
  const work = events.slice(0, -4);
  for (const [i, event] of work.entries()) {
    const before = work[i - 1];
    if (before) assert.ok(event.run_id === before.run_id ? event.at_ms! >= before.at_ms! : event.at_ms! > before.at_ms!);
  }
  // Tools that were wrapped by the other Armor are defined in the run that called them.
  assert.equal(events.filter(({ body }) => body.kind === "tool_added").length, 0);
});

test("of the prompt and the configuration only the hash is recorded, as Python makes it", async () => {
  const armor = new Armor({ agent, events: folder });
  await armor.run({ run_id: "run-1" }, () => {});
  const path = new EventFiles(folder).path("run-1");
  assert.ok(!readFileSync(path, "utf8").includes("synthetic refund agent"));
  const [config] = ask<{ hashes: string[] }>("values.py", [], { hashed: [agent.config] }).hashes;
  assert.deepEqual(start(read(path)[0]).context.agent, {
    name: "desk-agent", version: "1.4.0", model: "scripted-1", provider: "none", prompt_sha256: sha256(agent.prompt!), config_sha256: config,
  });
});

test("a change that kept the version is seen, and a secret does not get into a hash", async () => {
  const hashes = async (change: Partial<Agent>) => {
    const events: Event[] = [];
    await new Armor({ agent: { ...agent, ...change }, events: { append: (event) => void events.push(event) } }).run({}, () => {});
    const { prompt_sha256, config_sha256 } = start(events[0]).context.agent;
    return [prompt_sha256, config_sha256];
  };
  const [prompt, config] = await hashes({});
  assert.notEqual((await hashes({ prompt: "Another one." }))[0], prompt);
  assert.notEqual((await hashes({ config: { temperature: 1 } }))[1], config);
  assert.equal((await hashes({ config: { ...agent.config, api_key: "synthetic" } }))[1], config);
  assert.equal((await hashes({ config: { tools: ["create_refund"], temperature: 0 } }))[1], config);
});

test("what is not given is unknown, and what cannot be right is refused while the program starts", () => {
  const events = { append() {} };
  for (const wrong of [
    { name: " ", version: "1" }, { name: "a", version: "" }, { name: "a" }, { name: "a", version: "1", model: "" },
    { name: "a", version: "1", config: { stop: () => {} } },
  ]) {
    assert.throws(() => new Armor({ agent: wrong as never, events }), TypeError, JSON.stringify(wrong));
  }
  assert.throws(() => new Armor({ agent, events, organization: "" }), /org_id/);
  assert.throws(() => new Armor({ agent, events, plane: "staging" as never }), /plane/);
});

test("a run is found only in its own organization and project", async () => {
  await new Armor({ agent, events: folder, organization: "org-1" }).run({ run_id: "run-of-org-1" }, () => {});
  // verdicts.py reads for the organization "local".
  const [own, foreign] = ask<unknown[]>("verdicts.py", [folder], ["run-1", "run-of-org-1"]);
  assert.ok(own);
  assert.equal(foreign, null);
});
