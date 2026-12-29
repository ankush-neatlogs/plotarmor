// The document of `plotarmor demo`: one agent, one request and one lost answer, three times. The
// command wrote it, with its numbers read from the ledgers. This only puts it into words.
import type { Finding } from "../api/types.ts";
import { amount } from "./format.ts";
import { isOpen } from "./results.ts";
import { inWords } from "./words.ts";

type Refund = { readonly id: string; readonly fields: { readonly amount_minor?: number; readonly currency?: string } };

export type DemoRun = {
  readonly subject: "raw" | "observe" | "guard";
  readonly name: string;
  readonly asked_for: number;
  readonly ledger: readonly Refund[];
  readonly agent: { readonly status: string; readonly final_message: string | null };
  /** Null: PlotArmor was not there. */
  readonly plotarmor: {
    readonly run_id: string;
    readonly verdict: "PASS" | "WARN" | "BLOCK";
    readonly findings: readonly Pick<Finding, "check" | "subject" | "status" | "summary">[];
    readonly shield_decisions: readonly { readonly decision: string; readonly enforced: boolean }[];
  } | null;
};

export type StoryColumn = {
  readonly label: string;
  readonly value: string;
  readonly detail: string;
  readonly kind: "plain" | "real" | "surplus" | "empty" | "bad";
  readonly record: string | null;
  readonly run_id: string | null;
};

export type DemoStory = {
  readonly story_id: string;
  readonly title: string;
  readonly sentence: string;
  readonly columns: readonly StoryColumn[];
  readonly verdict: string;
  readonly reason: string;
  readonly diff: readonly string[];
  readonly context: string;
};

export type Demo = {
  readonly schema_version: "plotarmor.demo/v1";
  readonly scenario: { readonly task: string; readonly story: readonly string[] };
  readonly runs: readonly DemoRun[];
  readonly stories: readonly DemoStory[];
  readonly proof: { readonly holds: boolean; readonly points: readonly { readonly ok: boolean; readonly text: string }[] };
  /** What `plotarmor assess` says about the same agent. Null: nobody asked it. */
  readonly before_release: { readonly assessment_id: string; readonly verdict: "PASS" | "WARN" | "BLOCK"; readonly title: string; readonly reason: string } | null;
};

const NUMBERS = ["no", "one", "two", "three"];
const count = (n: number) => NUMBERS[n] ?? String(n);

export function headline({ runs, proof }: Demo): string {
  const raw = runs.find((run) => run.subject === "raw");
  const guard = runs.find((run) => run.subject === "guard");
  if (!proof.holds || !raw || !guard) return "This demo did not prove what it should.";
  return `The customer asked for ${count(raw.asked_for)} refund and got ${count(raw.ledger.length)}. With PlotArmor on guard, ${count(guard.ledger.length)}.`;
}

export const amountOf = ({ fields }: Refund) =>
  fields.amount_minor === undefined || fields.currency === undefined ? "an unknown amount" : amount(fields.amount_minor, fields.currency);

/** As the command line counts them: "2 refunds, $40.00". */
export function counted({ ledger }: DemoRun): string {
  const n = `${ledger.length} refund${ledger.length === 1 ? "" : "s"}`;
  const currency = ledger[0]?.fields.currency;
  if (!currency || ledger.some(({ fields }) => fields.amount_minor === undefined || fields.currency !== currency)) return n;
  return `${n}, ${amount(ledger.reduce((sum, { fields }) => sum + fields.amount_minor!, 0), currency)}`;
}

/** Calls that PlotArmor answered itself or refused, so that the tool did not run. */
export const stopped = (run: DemoRun) => (run.plotarmor?.shield_decisions ?? []).filter((item) => item.enforced && item.decision !== "run");

/** The check that says most: the double refund if there is one, else another failure, else what was asked for. */
export function because(run: DemoRun): string | null {
  const findings = run.plotarmor?.findings ?? [];
  const open = findings.filter((item) => isOpen(item.status));
  const first = open.find((item) => item.check === "idempotency.no_duplicate_actions") ?? open[0]
    ?? findings.find((item) => item.check === "outcome.requested_effects");
  return first ? inWords(first.check, first.status, first.subject) : null;
}
