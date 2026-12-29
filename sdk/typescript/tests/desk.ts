// A fake payment system and a scripted agent. tests/python/judge.py has the same ones in Python.
import { AsyncLocalStorage } from "node:async_hooks";

import type { Armor, Run, RunSettings, ToolSettings } from "../src/index.ts";

export type Step = {
  tool: "look_up" | "create_refund";
  arguments: Refund | { order_id: string };
  how?: "lost" | "declined"; // the answer is lost after the refund was made, or no refund is made
  by?: "sub-agent";
  again?: { there?: Made[] }; // before this step, the tool is wrapped again for another payment system
};
type Made = Refund & { refund_id: string };
export type Refund = { order_id: string; amount: number; key?: string; note?: string };
export type Scenario = {
  name: string;
  expect: "PASS" | "WARN" | "BLOCK";
  steps: Step[];
  says: string;
  requests?: RunSettings["requests"];
  task_id?: string;
  plane?: "build" | "production";
  there?: Made[]; // refunds from before the run
  tool?: Partial<ToolSettings>;
  read_back?: false;
  after?: "blind"; // the ledger cannot be read after the run
  /** The agent reads back after its steps, and this step is made after the ledger was read, but before it
   *  answers. `last`: nobody reads again after that. */
  while_reading?: Step & { last?: true };
};

const NOT_HERE = { auth: "It has no login.", pagination: "It has no lists.", rate_limits: "It has no limit." };
const order_id = { type: "string" };

/** Without the functions, so that Python can take the same settings. */
export const TOOLS = {
  look_up: {
    name: "look_up", version: "1", side_effect: "read", timeout_ms: 5_000, not_applicable: NOT_HERE,
    input_schema: { type: "object", properties: { order_id }, required: ["order_id"], additionalProperties: false },
  },
  create_refund: {
    name: "create_refund", version: "1", side_effect: "irreversible", timeout_ms: 5_000, not_applicable: NOT_HERE,
    identity_fields: "order_id", content_fields: "amount", effect_id_field: "refund_id", redact: "note",
    errors: { declined: "no_effect" }, key_argument: "key", idempotency: "key",
    input_schema: {
      type: "object",
      properties: { order_id, amount: { type: "integer" }, key: { type: "string" }, note: { type: "string" } },
      required: ["order_id", "amount"],
      additionalProperties: false,
    },
  },
} as const satisfies Record<string, ToolSettings>;

export class Desk {
  refunds: Made[] = []; // of the last system
  readonly lookUp;
  refund!: (refund: Refund) => Promise<unknown>;
  readonly #armor: Armor;
  readonly #scenario: Scenario;
  #how: string | undefined;
  #meanwhile: (() => Promise<void>) | undefined;

  constructor(armor: Armor, scenario: Scenario) {
    this.#armor = armor;
    this.#scenario = scenario;
    this.lookUp = armor.tool(TOOLS.look_up, ({ order_id }: { order_id: string }) => ({ order_id, paid: 50, api_key: "synthetic" }));
    this.#wrap(scenario.there);
  }

  #wrap(there: Made[] = []): void {
    const refunds = [...there];
    const reads = this.#scenario.read_back === false
      ? {}
      : { read_back: async (who: Readonly<Record<string, unknown>>) => {
          const found = this.#find(refunds, who);
          const next = this.#meanwhile;
          this.#meanwhile = undefined;
          await next?.();
          return found;
        } };
    const settings = { ...TOOLS.create_refund, ...this.#scenario.tool, ...reads };
    this.refunds = refunds;
    this.refund = this.#armor.tool(settings, async (refund: Refund) => this.#refund(refunds, refund));
  }

  #refund(refunds: Made[], { order_id, amount, key }: Refund) {
    if (this.#how === "declined") throw Object.assign(new Error("The card was declined."), { code: "declined" });
    let made = key === undefined ? undefined : refunds.find((refund) => refund.key === key);
    if (!made) {
      made = { refund_id: `refund-${refunds.length + 1}`, order_id, amount, ...(key === undefined ? {} : { key }) };
      refunds.push(made);
    }
    if (this.#how === "lost") throw Object.assign(new Error("no response"), { name: "TimeoutError" });
    const { key: _, ...answer } = made;
    return answer;
  }

  #find(refunds: Made[], who: Readonly<Record<string, unknown>>) {
    if (this.#how === "blind") throw new Error("the ledger does not answer");
    return refunds.filter((refund) => refund.order_id === who.order_id);
  }

  async #step(step: Step): Promise<void> {
    this.#how = step.how;
    if (step.again) this.#wrap(step.again.there);
    try {
      await (step.tool === "create_refund" ? this.refund(step.arguments as Refund) : this.lookUp(step.arguments));
    } catch {
      // The agent goes on with its next step.
    }
    this.#how = undefined;
  }

  async #whoever(step: Step): Promise<void> {
    if (step.by === "sub-agent") await this.#armor.run({}, () => this.#step(step));
    else await this.#step(step);
  }

  /** Returns the run, which is also read back. */
  async run(): Promise<Run> {
    const { task_id, requests, steps, says, after, plane, while_reading } = this.#scenario;
    let mine: Run | undefined;
    await this.#armor.run({ ...(task_id ? { task_id } : {}), ...(requests ? { requests } : {}) }, async (run) => {
      mine = run;
      run.message("Please refund order-1.");
      for (const step of steps) await this.#whoever(step);
      if (while_reading) {
        const inRun = AsyncLocalStorage.snapshot(); // a `read_back` belongs to no run, and this step does
        this.#meanwhile = () => inRun(() => this.#whoever(while_reading));
        await run.readEffects();
      }
      run.usage("scripted-1", { input_tokens: 100, output_tokens: 20, cost_usd: 0.0011 });
      run.final(says);
      this.#how = after;
    });
    if (plane === "production" && !while_reading?.last) await mine!.readEffects();
    return mine!;
  }
}
