import { describe, expect, it } from "vitest";
import type { Check, ClaimReport } from "../../src/api/types.ts";
import { dollars, percent } from "../../src/lib/format.ts";
import { alike, faultTable, picture, runNames, runsOf, type Report } from "../../src/lib/report.ts";
import { inWords } from "../../src/lib/words.ts";
import { shortIds, withNames } from "../../src/lib/text.ts";

const line = (run_id: string, faults: string[], outcome: string, effects: number | null = 1) => ({ run_id, faults, outcome, effects, calls: 2, cost_microusd: 5 });
const part = (runs: unknown, more: object = {}) => ({ details: { runs }, checks: [], ...more }) as unknown as ClaimReport;
const report = (parts: object, not_tried: Report["not_tried"] = []) =>
  ({ not_tried, parts: { toolcert: null, chaosbench: null, stability: null, receipts: null, economics: null, ...parts } }) as unknown as Report;

describe("the runs of a part", () => {
  it("keeps what is not there as unknown", () => {
    expect(runsOf(part([{ run_id: "a" }]))).toEqual([{ run_id: "a", calls: null, effects: null, cost_microusd: null, outcome: "not_assessed", faults: [] }]);
    expect(runsOf(part("something else"))).toEqual([]);
    expect(runsOf(null)).toEqual([]);
  });

  it("have names that say what was special about them", () => {
    const names = runNames(report({ stability: part([line("s", [], "met")]), chaosbench: part([line("c", ["pay: timeout_after_effect"], "met"), line("n", ["pay: brand_new"], "met")]) }));
    expect(names.get("s")).toBe("run 1 without a fault");
    expect(names.get("c")).toBe("the run with “reply lost after the write” in pay");
    expect(names.get("n")).toBe("the run with “brand new” in pay");
  });
});

describe("the table of faults", () => {
  const { tools, rows } = faultTable(report(
    { chaosbench: part([line("1", ["read: slow"], "met"), line("2", ["pay: slow"], "met"), line("3", ["pay: malformed_json"], "not_met", 2)]) },
    [{ fault: "auth_expired", tool: "pay", why: "nobody can renew it" }],
  ));

  it("puts failures first and what nobody tried last", () => {
    expect(tools).toEqual(["read", "pay"]);
    expect(rows.map((row) => [row.fault, row.failed, row.tried])).toEqual([["malformed_json", true, true], ["slow", false, true], ["auth_expired", false, false]]);
  });

  it("tells a fault that does not fit a tool from one that was not tried", () => {
    expect(rows[0]!.cells[0]).toBeNull();
    expect(rows[2]!.cells).toEqual([null, { why: "nobody can renew it" }]);
  });
});

describe("the pictures", () => {
  const duplicates = (measured: unknown) => ({ checks: [{ check: "chaos.duplicate_writes", measured }] });

  it("count each run once, and what nobody knows apart", () => {
    const shown = report({ chaosbench: part([line("1", ["a: slow"], "met"), line("2", ["a: slow"], "not_met", 2), line("3", ["a: slow"], "inconclusive")], duplicates(1)), stability: part([line("4", [], "met")]) });
    expect(picture(shown, "Faults")).toEqual({ good: 1, bad: 1, unknown: 1 });
    expect(picture(shown, "Actions")).toEqual({ good: 4, bad: 1, unknown: 0 });
    expect(picture(shown, "Repeats")).toEqual({ good: 1, bad: 0, unknown: 0 });
  });

  it("is not drawn when a number is missing", () => {
    expect(picture(report({}), "Tools")).toBeNull();
    expect(picture(report({ chaosbench: part([line("1", ["a: slow"], "met", null)], duplicates(0)) }), "Actions")).toBeNull();
    expect(picture(report({ chaosbench: part([line("1", ["a: slow"], "met")], duplicates(null)) }), "Actions")).toBeNull();
  });
});

it("joins checks that say the same, and never two with another status", () => {
  const check = (subject: string, status: string) => ({ check: "receipts.final_claims", subject, status, summary: "The same.", evidence: [subject] }) as unknown as Check;
  expect(alike([check("a", "met"), check("b", "met"), check("c", "inconclusive")]).map((item) => item.subjects)).toEqual([["a", "b"], ["c"]]);
});

it("rounds a share so that nearly all is not all", () => {
  expect([1, 0.996, 0.7647, 0.004, 0].map(percent)).toEqual(["100%", "99%", "76%", "under 1%", "0%"]);
});

it("writes dollars like the sentences of the report", () => {
  expect([2706, 5000, 0, 1_234_567_800].map(dollars)).toEqual(["$0.0027", "$0.0050", "$0.0000", "$1,234.5678"]);
});

it("explains a check in the words of the command line", () => {
  expect(inWords("toolcert.idempotency", "not_met", "pay")).toBe("Trying pay again is not safe: it can do the same thing twice.");
  expect(inWords("chaos.recovery", "inconclusive", null)).toMatch(/\? The records contradict each other\.$/);
  expect(inWords("chaos.recovery", "brand_new", null)).toMatch(/\?$/);
  expect(inWords("brand.new", "met", null)).toBe("brand.new");
});

it("names calls as the page does", () => {
  const names = new Map([["call-1", "call 1"], ["call-10", "call 10"]]);
  expect(withNames("call-10 retried call-1 after a timeout.", names)).toBe("Call 10 retried call 1 after a timeout.");
  expect(withNames("create_refund happened twice.", names)).toBe("create_refund happened twice.");
});

it("cuts only the ids of runs and calls", () => {
  expect(shortIds("call-289e74bcdf6247b0 in run-8d8a84f659574303a39cb526a12af09a")).toBe("call-289e74bc… in run-8d8a84f6…");
  expect(shortIds("card 4111111111111111, run-ticket-2107")).toBe("card 4111111111111111, run-ticket-2107");
});
