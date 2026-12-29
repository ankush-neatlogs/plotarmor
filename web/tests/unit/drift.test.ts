import { describe, expect, it } from "vitest";
import { examples } from "../../mock/api.ts";
import type { DriftReport } from "../../src/api/types.ts";
import { driftHeadline, driftSummary } from "../../src/lib/drift.ts";

describe("drift report view data", () => {
  it("keeps changed, unknown, and clear checks distinct", () => {
    const report = examples.drift_reports.find((item) => item.report_id === "drift-booking-2.1.0-w52") as DriftReport;
    const summary = driftSummary(report);
    expect(summary.changed.map((check) => check.check)).toEqual(["drift.model"]);
    expect(summary.unknown.map((check) => check.subject)).toEqual(["answer_time"]);
    expect(summary.clear).toHaveLength(5);
    expect(driftHeadline(report)).toBe("One difference needs attention.");
  });

  it("reports a clean comparison without inventing a difference", () => {
    const report = examples.drift_reports.find((item) => item.report_id === "drift-refund-1.4.0-w52") as DriftReport;
    expect(driftHeadline(report)).toBe("The running agent matches the certified record.");
  });
});
