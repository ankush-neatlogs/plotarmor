import type { DriftReport } from "../api/types.ts";

export type DriftSummary = {
  readonly changed: readonly DriftReport["checks"][number][];
  readonly unknown: readonly DriftReport["checks"][number][];
  readonly clear: readonly DriftReport["checks"][number][];
};

export function driftSummary(report: DriftReport): DriftSummary {
  const checks = Array.isArray(report.checks) ? report.checks : [];
  return checks.reduce<DriftSummary>((summary, check) => {
    if (check.status === "not_met") return { ...summary, changed: [...summary.changed, check] };
    if (check.status === "met" || check.status === "not_applicable") return { ...summary, clear: [...summary.clear, check] };
    return { ...summary, unknown: [...summary.unknown, check] };
  }, { changed: [], unknown: [], clear: [] });
}

export function driftHeadline(report: DriftReport): string {
  const { changed, unknown } = driftSummary(report);
  if (changed.length > 0) return `${changed.length} ${changed.length === 1 ? "difference" : "differences"} need attention.`;
  if (unknown.length > 0) return `${unknown.length} ${unknown.length === 1 ? "part" : "parts"} could not be compared.`;
  return "The running agent matches the certified record.";
}
