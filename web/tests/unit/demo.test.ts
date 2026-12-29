import { describe, expect, test } from "vitest";
import { because, counted, headline, stopped, type Demo, type DemoRun } from "../../src/lib/demo.ts";

const refund = (id: string, amount_minor = 2000, currency = "USD") => ({ id, fields: { amount_minor, currency } });
const run = (subject: DemoRun["subject"], ledger: DemoRun["ledger"], plotarmor: DemoRun["plotarmor"] = null): DemoRun =>
  ({ subject, name: subject, asked_for: 1, ledger, agent: { status: "completed", final_message: "Done." }, plotarmor });
const demo = (holds: boolean, ...runs: DemoRun[]) => ({ runs, proof: { holds, points: [] } }) as unknown as Demo;

describe("the demo in words", () => {
  test("counts what is in the ledger", () => {
    const [raw, guard] = [run("raw", [refund("refund-1"), refund("refund-2")]), run("guard", [refund("refund-1")])];
    expect(headline(demo(true, raw, guard))).toBe("The customer asked for one refund and got two. With PlotArmor on guard, one.");
    expect([counted(raw), counted(guard), counted(run("raw", []))]).toEqual(["2 refunds, $40.00", "1 refund, $20.00", "0 refunds"]);
  });

  test("never adds up amounts that do not belong together", () => {
    expect(counted(run("raw", [refund("refund-1"), refund("refund-2", 2000, "EUR")]))).toBe("2 refunds");
    expect(counted(run("raw", [refund("refund-1"), { id: "refund-2", fields: { currency: "USD" } }]))).toBe("2 refunds");
    expect(counted(run("raw", [refund("refund-1", 123456, "EUR")]))).toBe("1 refund, 1,234.56 EUR");
  });

  test("claims nothing when the proof does not hold or a run is absent", () => {
    const raw = run("raw", [refund("refund-1"), refund("refund-2")]);
    expect(headline(demo(false, raw, run("guard", [refund("refund-1")])))).toBe("This demo did not prove what it should.");
    expect(headline(demo(true, raw))).toBe("This demo did not prove what it should.");
  });

  test("names the double refund first, and shows only what was really stopped", () => {
    const finding = (check: string, status: "met" | "not_met") => ({ check, status, subject: "create_refund", summary: "" });
    const watched = run("observe", [], {
      run_id: "run-1", verdict: "BLOCK", shield_decisions: [{ decision: "replay", enforced: false }],
      findings: [finding("toolcert.idempotency", "not_met"), finding("idempotency.no_duplicate_actions", "not_met")],
    });
    expect(because(watched)).toBe("Something was done that nobody asked for.");
    expect(stopped(watched)).toEqual([]);
    expect(because(run("raw", []))).toBeNull();
  });
});
