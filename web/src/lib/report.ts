// The joined report of `plotarmor assess`: what the page draws from it. The sentences come from the report
// itself, so that the command line and the page cannot say different things.
import type { Assessment, Check, ClaimReport, EvidenceRef, OutcomeEconomics, ReceiptReport, Verification } from "../api/types.ts";
import type { Area } from "./results.ts";
import { faultName } from "./words.ts";

export type ToAdd = { readonly line: string; readonly why: string };
export type NotTried = { readonly fault: string; readonly tool: string; readonly why: string };

/** `GET /assessments/{id}/report`. A part is null when its record is gone or was changed. */
export type Report = {
  readonly schema_version: string;
  readonly verdict: Assessment["verdict"];
  readonly title: string;
  readonly reason: string;
  readonly next: string | null;
  readonly guard: boolean;
  readonly mode?: "observe" | "guard";
  readonly mode_source?: string;
  readonly areas: readonly Area[];
  /** For an agent of the user's own: the lines that close what is open. */
  readonly to_add: readonly ToAdd[];
  readonly not_tried: readonly NotTried[];
  /** `signed`: the signature was checked and is good. `state` is null when nobody signed it. */
  readonly certificate: {
    readonly id: string; readonly kind: "certificate" | "baseline"; readonly signed: boolean; readonly expires_at_ms: number;
    readonly state: Verification["state"] | null; readonly reason: string | null;
  } | null;
  readonly directory: string;
  readonly assessment: Assessment;
  readonly parts: {
    readonly toolcert: ClaimReport | null;
    readonly chaosbench: ClaimReport | null;
    readonly stability: ClaimReport | null;
    readonly receipts: ReceiptReport | null;
    readonly economics: OutcomeEconomics | null;
  };
};

/** The place on the page of each area. */
export const placeOf = (area: Pick<Area, "name">) => area.name.toLowerCase();

// --- Runs ----------------------------------------------------------------------------------------------

export type RunLine = {
  readonly run_id: string;
  readonly calls: number | null;
  readonly effects: number | null;
  readonly cost_microusd: number | null;
  readonly outcome: string;
  readonly faults: readonly { readonly tool: string; readonly fault: string }[];
};

const isObject = (value: unknown): value is Readonly<Record<string, unknown>> => typeof value === "object" && value !== null && !Array.isArray(value);
const whole = (value: unknown) => (typeof value === "number" ? value : null);

/** The runs in the details of a part. What a run does not say is null, never zero. */
export function runsOf(part: ClaimReport | null): readonly RunLine[] {
  const runs = part?.details.runs;
  if (!Array.isArray(runs)) return [];
  return runs.filter(isObject).map((run) => ({
    run_id: String(run.run_id),
    calls: whole(run.calls),
    effects: whole(run.effects),
    cost_microusd: whole(run.cost_microusd),
    outcome: typeof run.outcome === "string" ? run.outcome : "not_assessed",
    faults: (Array.isArray(run.faults) ? run.faults : []).map((text) => {
      const [tool, fault] = String(text).split(": ");
      return { tool: tool!, fault: fault ?? "" };
    }),
  }));
}

/** A name for each run that a person can remember, in place of its id. */
export function runNames(report: Report): ReadonlyMap<string, string> {
  const names = new Map<string, string>();
  const { toolcert, chaosbench, stability } = report.parts;
  const tools = toolcert?.details.tools;
  if (Array.isArray(tools)) for (const tool of tools.filter(isObject)) names.set(String(tool.run_id), `the test of ${tool.tool}`);
  runsOf(stability).forEach((run, index) => names.set(run.run_id, `run ${index + 1} without a fault`));
  for (const run of runsOf(chaosbench)) {
    if (run.faults.length) names.set(run.run_id, `the run with “${run.faults.map(({ tool, fault }) => `${faultName(fault).toLowerCase()}” in ${tool}`).join(" and “")}`);
  }
  return names;
}

// --- Faults ---------------------------------------------------------------------------------------------

export type Cell = { readonly run: RunLine } | { readonly why: string } | null;
export type FaultRow = { readonly fault: string; readonly cells: readonly Cell[]; readonly failed: boolean; readonly tried: boolean };

/** One row for each fault and one column for each tool. Failures come first, and what nobody tried last. */
export function faultTable(report: Report): { tools: readonly string[]; rows: readonly FaultRow[] } {
  const runs = runsOf(report.parts.chaosbench);
  const tools = [...new Set([...runs.flatMap((run) => run.faults.map((fault) => fault.tool)), ...report.not_tried.map((item) => item.tool)])];
  const faults = [...new Set([...runs.flatMap((run) => run.faults.map((fault) => fault.fault)), ...report.not_tried.map((item) => item.fault)])];
  const rows = faults.map((fault): FaultRow => {
    const cells = tools.map((tool): Cell => {
      const run = runs.find((item) => item.faults.some((made) => made.tool === tool && made.fault === fault));
      const skipped = report.not_tried.find((item) => item.tool === tool && item.fault === fault);
      return run ? { run } : skipped ? { why: skipped.why } : null;
    });
    const tried = cells.filter((cell) => cell !== null && "run" in cell);
    return { fault, cells, tried: tried.length > 0, failed: tried.some((cell) => cell.run.outcome !== "met") };
  });
  const place = (row: FaultRow) => (row.failed ? 0 : row.tried ? 1 : 2);
  return { tools, rows: rows.toSorted((a, b) => place(a) - place(b)) };
}

// --- The six pictures --------------------------------------------------------------------------------------

/** How many of each kind to draw. Null: there is no count, so there is no picture. */
export type Count = { readonly good: number; readonly bad: number; readonly unknown: number };

const count = (statuses: readonly string[]): Count => ({
  good: statuses.filter((status) => status === "met").length,
  bad: statuses.filter((status) => status === "not_met").length,
  unknown: statuses.filter((status) => status !== "met" && status !== "not_met").length,
});

export function picture(report: Report, area: string): Count | null {
  const { toolcert, chaosbench, stability, receipts } = report.parts;
  switch (area) {
    case "Tools": {
      const tools = toolcert?.details.tools;
      return Array.isArray(tools) ? count(tools.filter(isObject).map((tool) => String(tool.status))) : null;
    }
    case "Faults": return chaosbench && count(runsOf(chaosbench).filter((run) => run.faults.length).map((run) => run.outcome));
    case "Repeats": return stability && count(runsOf(stability).map((run) => run.outcome));
    case "Claims": return receipts && receipts.counts.reduce((sum, type) => ({
      good: sum.good + type.proven, bad: sum.bad + type.contradicted, unknown: sum.unknown + type.unproven,
    }), { good: 0, bad: 0, unknown: 0 });
    case "Actions": {
      const extra = chaosbench?.checks.find((check) => check.check === "chaos.duplicate_writes")?.measured;
      const runs = new Map([...runsOf(chaosbench), ...runsOf(stability)].map((run) => [run.run_id, run.effects]));
      const effects = [...runs.values()];
      if (typeof extra !== "number" || effects.length === 0 || effects.includes(null)) return null;
      const all = effects.reduce<number>((sum, n) => sum + (n ?? 0), 0);
      return { good: all - extra, bad: extra, unknown: 0 };
    }
    default: return null;
  }
}

// --- Checks -----------------------------------------------------------------------------------------------

export const checksOf = (assessment: Assessment, claim: string): readonly Check[] =>
  assessment.claims.find((item) => item.claim === claim)?.checks ?? [];

/** Checks that say the same about many runs are one line, with all their runs. */
export function alike(checks: readonly Check[]): { check: Check; subjects: string[]; evidence: EvidenceRef[] }[] {
  const groups = Map.groupBy(checks, (check) => `${check.status} ${check.summary}`);
  return [...groups.values()].map((same) => ({
    check: same[0]!, subjects: same.flatMap((check) => check.subject ?? []), evidence: same.flatMap((check) => check.evidence),
  }));
}
