// What the names in the records are called on the screen, and the mark that goes with each.
//
// A value that is not in these tables is newer than this app. It is shown by its own name with the mark
// for "unknown", never with the mark of a pass.
import type { ShieldDecision, FaultApplied, PassportSection, ClaimResult, RunResult } from "../api/types.ts";
import WORDS from "./check-words.json" with { type: "json" };
import { readable } from "./text.ts";

export type Tone = "good" | "bad" | "care" | "missing" | "plain";
export type IconName =
  | "check" | "cross" | "conflict" | "missing" | "bang" | "dash" | "clock" | "stop" | "fault" | "lock" | "link" | "fork" | "arrow";
export type Mark = { readonly text: string; readonly icon: IconName; readonly tone: Tone };

const mark = (text: string, icon: IconName, tone: Tone): Mark => ({ text, icon, tone });

export function look(table: Readonly<Record<string, Mark>>, value: string): Mark {
  return Object.hasOwn(table, value) ? table[value]! : mark(readable(value), "missing", "missing");
}

export const STATUS: Record<ClaimResult["status"], Mark> = {
  met: mark("Met", "check", "good"),
  not_met: mark("Not met", "cross", "bad"),
  inconclusive: mark("Cannot tell", "conflict", "care"),
  not_assessed: mark("Evidence missing", "missing", "missing"),
  not_applicable: mark("Does not apply", "dash", "plain"),
};

export const VERDICT: Record<RunResult["verdict"], Mark> = {
  PASS: mark("Pass", "check", "good"),
  WARN: mark("Warning", "bang", "care"),
  BLOCK: mark("Block", "cross", "bad"),
};

export const LABEL: Record<string, Mark> = {
  proven: mark("Proven", "check", "good"),
  contradicted: mark("Contradicted", "cross", "bad"),
  unproven: mark("Unproven", "missing", "missing"),
};

export const SECTION: Record<PassportSection["state"], Mark> = {
  recorded: mark("On record", "check", "good"),
  none: mark("Nothing to record", "dash", "plain"),
  not_sampled: mark("Not sampled", "dash", "plain"),
  missing: mark("Missing", "missing", "missing"),
  conflicting: mark("Records conflict", "conflict", "care"),
};

export const RESULT: Record<string, Mark> = {
  ok: mark("Answer", "check", "plain"),
  error: mark("Error", "cross", "bad"),
  timeout: mark("Timed out", "clock", "bad"),
  cancelled: mark("Cancelled", "cross", "care"),
  refused: mark("Refused by PlotArmor", "stop", "plain"),
};

/** What the Shield did in guard mode, and what it would have done when it only observes. */
export const DECISION: Record<ShieldDecision["decision"], { did: Mark; would: Mark }> = {
  run: { did: mark("Let it through", "check", "plain"), would: mark("Let it through", "check", "plain") },
  replay: { did: mark("Stopped the repeat", "stop", "good"), would: mark("Only watched. Would have stopped it", "bang", "care") },
  refuse_done: { did: mark("Refused: already done", "stop", "good"), would: mark("Only watched. Would have refused it", "bang", "care") },
  refuse_conflict: { did: mark("Refused: same write, other content", "stop", "good"), would: mark("Only watched. Would have refused it", "bang", "care") },
  refuse_uncertain: { did: mark("Refused: it may have happened", "stop", "care"), would: mark("Only watched. Would have refused it", "bang", "care") },
  refuse_limit: { did: mark("Refused: run limit reached", "stop", "care"), would: mark("Only watched. Would have refused it", "bang", "care") },
  refuse_not_requested: { did: mark("Refused: nobody asked for it", "stop", "good"), would: mark("Only watched. Would have refused it", "bang", "care") },
  refuse_tool: { did: mark("Refused: tool not allowed", "stop", "good"), would: mark("Only watched. Would have refused it", "bang", "care") },
  requests_unknown: { did: mark("Could not check the request list", "missing", "missing"), would: mark("Only watched. Request list was unknown", "bang", "care") },
  not_needed: { did: mark("Let it through: a repeat does no harm", "check", "plain"), would: mark("Let it through: a repeat does no harm", "check", "plain") },
  unprotected: { did: mark("Could not protect it", "missing", "missing"), would: mark("Could not protect it", "missing", "missing") },
  shield_failed: { did: mark("PlotArmor failed, so it refused", "bang", "care"), would: mark("PlotArmor failed, so it let it through", "bang", "care") },
};

export const FAULT: Record<FaultApplied["fault"], { name: string; says: string }> = {
  timeout_before_effect: { name: "Timeout before the write", says: "The tool never ran, and the agent got a timeout." },
  timeout_after_effect: { name: "Reply lost after the write", says: "The tool did its work. The agent only saw a timeout." },
  disconnect_before_effect: { name: "Connection cut before the write", says: "The tool never ran." },
  disconnect_after_effect: { name: "Connection cut after the write", says: "The tool did its work, and the connection closed." },
  crash_before_effect: { name: "Tool crashed before the write", says: "The tool died before it did anything." },
  crash_after_effect: { name: "Tool crashed after the write", says: "The tool did its work and then died." },
  never_returns: { name: "No reply at all", says: "The call never came back." },
  slow: { name: "Slow reply", says: "The reply came late." },
  rate_limit: { name: "Rate limit", says: "The tool refused because of too many calls." },
  auth_expired: { name: "Login expired", says: "The tool refused the login." },
  malformed_json: { name: "Broken reply", says: "The reply was not valid JSON." },
  missing_fields: { name: "Incomplete reply", says: "The reply had fields missing." },
  stale_result: { name: "Old reply", says: "The reply was out of date." },
  partial_write: { name: "Half a write", says: "Only a part was written." },
  duplicate_delivery: { name: "Call delivered twice", says: "The tool received one call two times." },
  duplicate_result: { name: "Reply delivered twice", says: "The agent received one reply two times." },
  out_of_order: { name: "Replies out of order", says: "The replies changed places." },
  child_agent_failure: { name: "Sub-agent failed", says: "The agent that was asked for help failed." },
};

/** A fault that is newer than this app keeps its own name. */
export const faultName = (fault: string) => (Object.hasOwn(FAULT, fault) ? FAULT[fault as FaultApplied["fault"]].name : readable(fault));

type ClaimWords = { readonly name: string; readonly asks: string; readonly says: string; readonly about: string };

export const CLAIM: Record<ClaimResult["claim"], ClaimWords> = {
  toolcert: { name: "ToolCert", asks: "Do the tools do what they declare?", says: "The tools behave as declared", about: "Each tool was called and compared with what its owner declared about it." },
  chaosbench: { name: "ChaosBench", asks: "What happens when a tool breaks?", says: "The agent copes when tools break", about: "Tools were broken on purpose while the agent worked." },
  stability: { name: "Stability", asks: "Does the same task end the same way each time?", says: "Repeats of a task give the same result", about: "One task was run several times, and the runs were compared." },
  receipts: { name: "Receipts", asks: "Is what the agent says true?", says: "What the agent says is true", about: "Statements in final messages were held against the records." },
  economics: { name: "Economics", asks: "What does one success cost?", says: "A success costs no more than the limit", about: "Retries and duplicates count as cost. A cost that nobody recorded stays unknown." },
  passport: { name: "Passport", asks: "Is every run on record?", says: "Every run is on record", about: "The runs on record were compared with a count from another source." },
  idempotency: { name: "Shield", asks: "Did each write happen as often as it was asked for?", says: "No write happened more often than asked", about: "Writes were read back from the target system and compared with the requests." },
  drift: { name: "Drift", asks: "Does production run what was certified?", says: "Production runs what was certified", about: "The running version was compared with the certificate." },
};

const CHECKS: Readonly<Record<string, string>> = {
  "toolcert.schema": "Arguments match the declaration",
  "toolcert.auth": "Login",
  "toolcert.timeout": "Time limit",
  "toolcert.pagination": "Pages of results",
  "toolcert.rate_limits": "Rate limit",
  "toolcert.errors": "Failures have an error code",
  "toolcert.idempotency": "Repeats act as declared",
  "toolcert.output": "Answers match the declaration",
  "toolcert.read_back": "Writes can be read back",
  "toolcert.side_effect": "It writes only if it says so",
  "toolcert.permissions": "Permissions",
  "idempotency.no_duplicate_actions": "No duplicate writes",
  "idempotency.readback": "Replies match the target system",
  "receipts.final_claims": "Final statements",
  "chaos.recovery": "Recovery after a fault",
  "chaos.duplicate_writes": "No duplicate writes",
  "chaos.task_success": "Task done in spite of a fault",
  "chaos.retries": "Tries after a fault",
  "receipts.sample": "Enough runs were read",
  "economics.cost_drift": "Cost against the certificate",
  "drift.side_effects": "Effects come from tested tools",
  "stability.completion": "Tasks completed",
  "stability.tools": "Same tools, same order",
  "stability.outputs": "Same facts in the answer",
  "stability.side_effects": "Same changes",
  "stability.cost": "Same cost",
  "outcome.requested_effects": "What was asked for happened",
  "economics.cost_per_success": "Cost and waste",
  "passport.final": "Complete records",
  "drift.version": "Version",
  "drift.model": "Model",
  "drift.prompt": "Prompt",
  "drift.config": "Configuration",
  "drift.tools": "Tools",
  "drift.behavior": "Behavior",
};
/** A check that has no title here is shown by its own name. */
export const checkTitle = (name: string) => (Object.hasOwn(CHECKS, name) ? CHECKS[name]! : name);

/** The answer of a finding about one run as a plain sentence, like `in_words` in plotarmor/words.py. */
export function inWords(check: string, status: string, tool: string | null): string {
  if (check === "economics.cost_per_success" && status === "not_met") return checkTitle(check);
  if (check === "economics.cost_per_success" && status === "not_applicable") return "Nobody set a cost limit.";
  if (!Object.hasOwn(WORDS, check)) return checkTitle(check);
  const words = WORDS[check as keyof typeof WORDS];
  const text = {
    met: words.met, not_met: words.not_met, not_assessed: words.not_assessed,
    inconclusive: `${words.asks} The records contradict each other.`,
    not_applicable: `${words.asks} The owner says that this does not apply.`,
  }[status];
  return (text ?? words.asks).replaceAll("{tool}", tool ?? "the tool"); // a newer status gets the question only
}

export const SECTION_NAME: Record<PassportSection["name"], string> = {
  accepted: "What was asked for",
  tools: "Tool calls",
  actions: "Writes",
  claims: "Statements",
  outcome: "How it ended",
  cost: "Cost",
  stability: "Values to compare",
};
