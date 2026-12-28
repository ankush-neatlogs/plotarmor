// What a result or a certificate is called, and what an agent's results say together.
import type { Assessment, Certificate, ClaimResult, Finding, Passport, RunResult, Verification } from "../api/types.ts";
import { plural } from "./format.ts";
import type { Mark } from "./words.ts";
import { CLAIM } from "./words.ts";

const WRONG: Partial<Record<Verification["state"], string>> = {
  invalid: "Not valid: it is not what was signed",
  key_withdrawn: "Not valid: its key was withdrawn",
  mismatch: "Not valid: it is for something else",
};

/** Only a certificate that was verified just now is called "Certified". Everything else falls short of it. */
export function certificateMark(certificate: Certificate, verification: Verification | undefined, now: number): Mark {
  if (verification?.state === "revoked") return { text: "Taken back", icon: "cross", tone: "bad" };
  const wrong = verification && WRONG[verification.state];
  if (wrong) return { text: wrong, icon: "cross", tone: "bad" };
  if (certificate.kind !== "certificate") return { text: "Not certified", icon: "bang", tone: "care" };
  if (verification?.state === "expired" || certificate.expires_at_ms <= now) return { text: "Expired", icon: "clock", tone: "bad" };
  if (verification?.state === "not_checked") return { text: "Signature not checked", icon: "missing", tone: "missing" };
  if (verification?.state !== "valid") return { text: "Not verified", icon: "missing", tone: "missing" };
  return { text: "Certified", icon: "check", tone: "good" };
}

export function verdictMark(assessment: Assessment): Mark {
  const live = assessment.plane === "production";
  switch (assessment.verdict) {
    case "PASS": return { text: live ? "As certified" : "Passed", icon: "check", tone: "good" };
    case "WARN": return { text: live ? "Warning" : "Not certified", icon: "bang", tone: "care" };
    case "BLOCK":
      // Nothing is stopped by this result alone, and missing evidence is not a proven failure.
      if (live && !openChecks(assessment).some(({ check }) => check.status === "not_met")) return { text: "Not proven", icon: "missing", tone: "missing" };
      return { text: live ? "Not as certified" : "Blocked", icon: "cross", tone: "bad" };
    default: return { text: String(assessment.verdict), icon: "missing", tone: "missing" }; // a newer service
  }
}

export const isOpen = (status: string) => status !== "met" && status !== "not_applicable";

/** The one finding to show when there is room for one: a duplicate, then a false statement, then the rest. */
export function mainFinding(result: RunResult): Finding | undefined {
  const first = ["idempotency.no_duplicate_actions", "receipts.final_claims", "outcome.requested_effects"];
  const place = (finding: Finding) =>
    (finding.required ? 0 : 100) + (finding.status === "not_met" ? 0 : 10) + (first.indexOf(finding.check) + 1 || first.length + 1);
  return result.findings.filter((finding) => isOpen(finding.status)).sort((a, b) => place(a) - place(b))[0];
}

/** The checks that keep a result from a pass, those that failed first. */
export function openChecks(assessment: Assessment) {
  const order = ["not_met", "inconclusive", "not_assessed"];
  const place = (status: string) => (order.indexOf(status) + 1 || order.length + 1);
  return assessment.claims
    .flatMap((claim) => claim.checks.filter((check) => isOpen(check.status)).map((check) => ({ claim: claim.claim, check })))
    // A write that happened twice comes before every other failure, as on the command line.
    .sort((a, b) => place(a.check.status) - place(b.check.status) || Number(b.check.check === ACTIONS) - Number(a.check.check === ACTIONS));
}

export type Area = { readonly name: string; readonly claim: ClaimResult["claim"]; readonly status: ClaimResult["status"]; readonly text: string };

const AREAS: Partial<Record<ClaimResult["claim"], string>> = {
  toolcert: "Tools", chaosbench: "Faults", receipts: "Claims", stability: "Repeats", economics: "Cost",
};
const ACTIONS = "chaos.duplicate_writes"; // one check, about every write in every run

/** The six lines of `plotarmor assess`, from the same sentences in the record. Empty for a result without them. */
export function areas(assessment: Assessment): readonly Area[] {
  const said = new Map(assessment.claims.map((claim) => [claim.claim, claim]));
  if (assessment.plane !== "build" || assessment.claims.every((claim) => !claim.headline)) return [];
  const area = (claim: ClaimResult["claim"]): Area[] => {
    const found = said.get(claim);
    return found ? [{ name: AREAS[claim]!, claim, status: found.status, text: found.headline ?? found.checks[0]?.summary ?? "" }] : [];
  };
  const writes = said.get("chaosbench")?.checks.find((check) => check.check === ACTIONS);
  return [
    ...area("toolcert"), ...area("chaosbench"),
    { name: "Actions", claim: "chaosbench", status: writes?.status ?? "not_assessed", text: writes?.summary ?? "Nobody counted the writes." },
    ...area("receipts"), ...area("stability"), ...area("economics"),
  ];
}

type Policy = { readonly limits: Readonly<Record<string, unknown>>; readonly repeats?: number };

/** The limits by name. An assessment by PlotArmor holds the whole policy of the owner. */
export function limitsOf(assessment: Assessment): Readonly<Record<string, unknown>> {
  const all = assessment.limits as Readonly<Record<string, unknown>> & Partial<Policy>;
  return all.schema_version === "plotarmor.policy/v1" && all.limits ? { repeats: all.repeats, ...all.limits } : all;
}

/** The result is about the agent with PlotArmor in its way. Without it, the agent may do worse. */
export const isGuarded = (assessment: Assessment) => limitsOf(assessment).shield === "guard";

export function cause(assessment: Assessment): string {
  const first = openChecks(assessment)[0];
  if (first) return first.check.summary;
  const open = assessment.claims.find((claim) => claim.status !== "met");
  if (open) return `${CLAIM[open.claim]?.says ?? open.claim}: nothing was checked.`;
  const runs = assessment.coverage?.covered_runs ?? assessment.run_ids.length;
  return `Every claim was met in ${plural(runs, "recorded run")}.`;
}

export type AgentState = {
  readonly name: string;
  readonly build: Assessment | null; // the newest build result
  readonly certificate: Certificate | null; // the newest one, also of an older version
  readonly production: Assessment | null; // the newest window
};

/** The state of each agent, worked out from the newest results. Those that need a look come first. */
export function agentStates(
  assessments: readonly Assessment[], certificates: readonly Certificate[], passports: readonly Passport[],
): AgentState[] {
  const names = new Set([...assessments, ...passports].map((record) => record.agent.name));
  for (const certificate of certificates) names.add(certificate.assessment.agent.name);
  const newest = <T>(records: readonly T[], at: (record: T) => number): T | null =>
    records.reduce<T | null>((best, record) => (best === null || at(record) > at(best) ? record : best), null);
  const states = [...names].map((name): AgentState => {
    const mine = assessments.filter((assessment) => assessment.agent.name === name);
    return {
      name,
      build: newest(mine.filter((item) => item.plane === "build"), (item) => item.created_at_ms),
      certificate: newest(certificates.filter((item) => item.assessment.agent.name === name), (item) => item.issued_at_ms),
      production: newest(mine.filter((item) => item.plane === "production"), (item) => item.window?.to_ms ?? item.created_at_ms),
    };
  });
  return states.sort((a, b) => (a.name < b.name ? -1 : 1));
}

export type Need = "production" | "certificate" | "unchecked" | "build" | "warning" | "untested" | "none";

/** What needs a look first. The order of this list is the order on the page. */
const NEEDS: readonly Need[] = ["production", "certificate", "build", "warning", "unchecked", "untested", "none"];

export function needOf({ build, certificate, production }: AgentState, verification: Verification | undefined, now: number): Need {
  if (production?.verdict === "BLOCK") return "production";
  if (certificate && certificateMark(certificate, verification, now).tone === "bad") return "certificate";
  if (build?.verdict === "BLOCK") return "build";
  if (build?.verdict === "WARN" || production?.verdict === "WARN") return "warning";
  if (certificate && certificateMark(certificate, verification, now).tone === "missing") return "unchecked";
  return build || certificate || production ? "none" : "untested";
}

export const byNeed = (a: Need, b: Need) => NEEDS.indexOf(a) - NEEDS.indexOf(b);

/** The whole list in one sentence. */
export function summary(needs: readonly Need[]): string {
  const count = (need: Need) => needs.filter((item) => item === need).length;
  const parts = [
    [count("production"), "needs a look in production", "need a look in production"],
    [count("certificate"), "lost its certificate", "lost their certificates"],
    [count("build"), "has a new version that is blocked", "have a new version that is blocked"],
    [count("warning"), "has a warning", "have a warning"],
    [count("unchecked"), "has a certificate that nobody could check", "have a certificate that nobody could check"],
    [count("untested"), "was never tested", "were never tested"],
  ] as const;
  const said = parts.filter(([n]) => n > 0).map(([n, one, many], index) => `${n}${index === 0 ? (n === 1 ? " agent" : " agents") : ""} ${n === 1 ? one : many}`);
  if (said.length === 0) return `${plural(needs.length, "agent")}, and nothing needs a look.`;
  return `${said.length > 1 ? `${said.slice(0, -1).join(", ")} and ${said.at(-1)}` : said[0]}.`;
}
