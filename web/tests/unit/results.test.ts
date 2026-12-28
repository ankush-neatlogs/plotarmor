import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { examples } from "../../mock/api.ts";
import type { Assessment, Certificate, Verification } from "../../src/api/types.ts";
import { agentStates, areas, byNeed, cause, certificateMark, isGuarded, limitsOf, needOf, openChecks, summary, verdictMark, type Area } from "../../src/lib/results.ts";

const certificates = examples.certificates.map((item): Certificate => JSON.parse(item.payload));
const pick = (kind: string) => certificates.find((item) => item.kind === kind)!;
const now = examples.now_ms;
const verified = (state: Verification["state"]): Verification => ({ state, reason: "", checked_at_ms: now, revocation: null }) as Verification;

describe("what a certificate is called", () => {
  it("is certified only when it was verified, is in time and came from a pass", () => {
    expect(certificateMark(pick("certificate"), verified("valid"), now).text).toBe("Certified");
    const others = [undefined, ...(["expired", "revoked", "invalid", "unknown_key", "not_checked", "key_withdrawn", "revocation_unknown", "mismatch", "not_yet_valid"] as const).map(verified)];
    for (const verification of others) {
      const mark = certificateMark(pick("certificate"), verification, now);
      expect(mark.text).not.toBe("Certified");
      expect(mark.tone).not.toBe("good");
    }
    expect(certificateMark(pick("certificate"), verified("valid"), pick("certificate").expires_at_ms).text).toBe("Expired");
  });

  it("never calls a baseline certified", () => {
    for (const state of ["not_certified", "expired", "revocation_unknown"] as const) {
      const mark = certificateMark(pick("baseline"), verified(state), now);
      expect(mark).toMatchObject({ text: "Not certified", tone: "care" });
    }
  });

  it("does not show a warning or an unknown verdict as good", () => {
    const [any] = examples.assessments;
    expect(verdictMark({ ...any!, plane: "build", verdict: "WARN" })).toMatchObject({ text: "Not certified", tone: "care" });
    const live = examples.assessments.find((item) => item.plane === "production" && item.verdict === "BLOCK")!;
    expect(verdictMark(live).text).toBe("Not as certified");
    const unknown = live.claims.map((claim) => ({ ...claim, checks: claim.checks.filter((check) => check.status !== "not_met") }));
    expect(verdictMark({ ...live, claims: unknown })).toMatchObject({ text: "Not proven", tone: "missing" });
    expect(verdictMark({ ...any!, verdict: "MAYBE" as never }).tone).toBe("missing");
  });
});

describe("the state of the agents", () => {
  const states = agentStates(examples.assessments, certificates, examples.passports);
  const state = (name: string) => states.find((item) => item.name === name)!;

  it("keeps the certificate of an older version beside a newer test", () => {
    expect(state("refund-agent").build?.agent.version).toBe("1.5.0");
    expect(state("refund-agent").certificate?.assessment.agent.version).toBe("1.4.0");
    expect(state("refund-agent").production?.verdict).toBe("PASS");
  });

  it("lists an agent that has runs but no result", () => {
    expect(state("access-agent")).toEqual({ name: "access-agent", build: null, certificate: null, production: null });
  });

  it("puts what needs a look first", () => {
    const need = (name: string, verification?: Verification) => needOf(state(name), verification, now);
    expect(need("booking-agent", verified("valid"))).toBe("production");
    expect(need("outreach-agent", verified("revoked"))).toBe("certificate");
    expect(need("refund-agent", verified("valid"))).toBe("build");
    expect(need("refund-agent", verified("not_checked"))).toBe("build");
    expect(needOf({ ...state("refund-agent"), build: null }, verified("not_checked"), now)).toBe("unchecked");
    expect(need("access-agent")).toBe("untested");
    expect((["none", "production", "untested", "build"] as const).toSorted(byNeed)).toEqual(["production", "build", "untested", "none"]);
  });

  it("sums the list up in a sentence", () => {
    expect(summary(["production", "untested", "untested", "none"])).toBe("1 agent needs a look in production and 2 were never tested.");
    expect(summary(["none"])).toBe("1 agent, and nothing needs a look.");
  });
});

describe("the cause", () => {
  it("names what failed before what is missing", () => {
    const blocked = examples.assessments.find((item) => item.assessment_id === "assessment-refund-1.5.0")!;
    expect(cause(blocked)).toMatch(/happened twice/);
    expect(openChecks(blocked).map(({ check }) => check.status)).toEqual(["not_met", "not_met", "not_assessed", "not_assessed"]);
  });
});

describe("the six lines of plotarmor assess", () => {
  // Written by the command itself. tests/test_assess.py holds the same file against the Python code.
  const report = JSON.parse(readFileSync(new URL("./assess-report.json", import.meta.url), "utf8")) as { areas: Area[]; assessment: Assessment };

  it("are the same on the page as on the command line", () => {
    expect(areas(report.assessment)).toEqual(report.areas.map(({ name, claim, status, text }) => ({ name, claim, status, text })));
    expect(areas(report.assessment).map((area) => area.name)).toEqual(["Tools", "Faults", "Actions", "Claims", "Repeats", "Cost"]);
  });

  it("put a write that happened twice before every other failure", () => {
    expect(openChecks(report.assessment)[0]!.check.check).toBe("chaos.duplicate_writes");
    expect(cause(report.assessment)).toMatch(/too many\.$/);
  });

  it("show the limits of the owner and the guard", () => {
    expect(limitsOf(report.assessment)).toMatchObject({ repeats: 2, max_duplicate_writes: 0 });
    expect(isGuarded(report.assessment)).toBe(false);
  });
});
