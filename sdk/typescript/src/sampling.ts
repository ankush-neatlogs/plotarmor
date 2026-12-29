// Which runs get receipts: a check of each claim in the final message of the agent.
//
// Only receipts are sampled. Every event of every run is recorded, whatever the rule says.
import { canonical, sha256 } from "./canonical.ts";
import { check } from "./check.ts";
import type { SamplingRule } from "./contract.ts";

/**
 * `salt` is any text that the agent cannot see. With `per_10000: 500`, 5% of the runs are due.
 * `minimum` is for whoever closes the window: they add runs until there are so many.
 */
export type Sampling = SamplingRule & {
  /** A run that called one of these tools is always due. */
  readonly high_risk_tools?: readonly string[];
};

/** `reason` is recorded at the end of the run, so a missing receipt is explained by the record itself. */
export type Receipts = { readonly status: "due" | "sampled_out"; readonly reason: string };

/** The same answer as `SamplingRule.due` in Python, so anyone with the rule can check it. */
export function isDue(rule: SamplingRule, runId: string): boolean {
  return BigInt(`0x${sha256(`${rule.salt}\n${runId}`)}`) * 10_000n < BigInt(rule.per_10000) << 256n;
}

export class Sampler {
  readonly #rule: SamplingRule | null;
  /** The names in `high_risk_tools`. */
  readonly risky: ReadonlySet<string>;

  constructor(sampling: Sampling | undefined) {
    const { high_risk_tools: risky = [], ...rule } = sampling ?? {};
    this.risky = new Set(risky);
    this.#rule = sampling ? (rule as SamplingRule) : null;
    if (this.#rule) {
      check("SamplingRule", this.#rule);
      if (this.#rule.per_10000 > 10_000) throw new TypeError("receipts.per_10000 must be at most 10000");
    }
  }

  /** `called` are the tools that the run and its sub-agents called. */
  decide(runId: string, called: Iterable<string>): Receipts {
    const rule = this.#rule;
    if (!rule) return { status: "due", reason: "" };
    const risky = [...called].find((name) => this.risky.has(name));
    if (risky !== undefined) return { status: "due", reason: `receipts due: ${risky} is a high risk tool` };
    const name = sha256(canonical({ salt: rule.salt, per_10000: rule.per_10000, minimum: rule.minimum }));
    if (isDue(rule, runId)) return { status: "due", reason: `receipts due by sampling rule ${name}` };
    return {
      status: "sampled_out",
      reason: `receipts sampled out: ${rule.per_10000} of 10000 runs are due by sampling rule ${name}, and this one ` +
        `is not, unless it is needed to reach the minimum of ${rule.minimum}. All events are recorded`,
    };
  }
}
