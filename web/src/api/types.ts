// Generated from ../schemas by scripts/make-types.ts. Do not edit it: run `npm run types`.

export type AcceptedJob = {
  readonly job_id: string;
  readonly answer: Payload;
  readonly shared: boolean;
};

export type Action = {
  readonly tool: string;
  readonly identity: Readonly<Record<string, unknown>>;
  readonly requested: number | null;
  readonly effect_ids: readonly (string)[];
  readonly call_ids: readonly (string)[];
  readonly idempotency_keys: readonly (string)[];
  readonly status: "met" | "not_met" | "not_assessed" | "inconclusive" | "not_applicable";
};

export type ActionReceipt = {
  readonly receipt_id: string;
  readonly run_id: string;
  readonly action: ExternalAction;
  readonly slot: number;
  readonly state: "claimed" | "uncertain" | "accepted" | "done" | "failed";
  readonly call_ids: readonly (string)[];
  readonly stopped_call_ids: readonly (string)[];
  readonly issued_at_ms: number;
  readonly effect_id: string | null;
  readonly confirmed_by: "response" | "read_back" | "person" | "job" | "total" | null;
  readonly result_expires_at_ms: number | null;
  readonly evidence: readonly (EvidenceRef)[];
  readonly schema_version: "plotarmor.action-receipt/v1";
};

export type ActionRecord = {
  readonly org_id: string;
  readonly project_id: string;
  readonly action_key: string;
  readonly slot: number;
  readonly attempt_number: number;
  readonly state: "claimed" | "uncertain" | "accepted" | "done" | "failed";
  readonly tool: string;
  readonly content_sha256: string;
  readonly attempt: Attempt;
  readonly effect_id: string | null;
  readonly result: Payload | null;
  readonly confirmed_by: "response" | "read_back" | "person" | "job" | "total" | null;
  readonly finished_at_ms: number | null;
  readonly extra_effect_ids: readonly (string)[];
  readonly settlements: readonly (Settlement)[];
  readonly job: AcceptedJob | null;
};

export type Agent = {
  readonly name: string;
  readonly version: string;
};

export type AgentVersion = {
  readonly name: string;
  readonly version: string;
  readonly model: string | null;
  readonly provider: string | null;
  readonly prompt_sha256: string | null;
  readonly config_sha256: string | null;
};

export type Assessment = {
  readonly assessment_id: string;
  readonly org_id: string;
  readonly project_id: string;
  readonly plane: "build" | "production";
  readonly agent: AgentVersion;
  readonly tools: readonly (ToolPin)[];
  readonly run_ids: readonly (string)[];
  readonly limits: Readonly<Record<string, unknown>>;
  readonly claims: readonly (ClaimResult)[];
  readonly verdict: "PASS" | "WARN" | "BLOCK";
  readonly rules_version: string;
  readonly created_at_ms: number;
  readonly window: Window | null;
  readonly coverage: Coverage | null;
  readonly baseline_id: string | null;
  readonly baseline_sha256: string | null;
  readonly schema_version: "plotarmor.assessment/v1";
};

export type Attempt = {
  readonly run_id: string;
  readonly call_id: string;
  readonly at_ms: number;
  readonly settles_at_ms: number;
  readonly known_effect_ids: readonly (string)[] | null;
  readonly total: TotalRead | null;
  readonly read_at_ms: number | null;
};

export type BeforeWriteAnswer = {
  readonly question: string;
  readonly answer: boolean;
  readonly probability: number;
};

export type BeforeWriteDecision = {
  readonly call_id: string;
  readonly outcome: "not_asked" | "passed" | "marked" | "held" | "failed";
  readonly enforced: boolean;
  readonly reason: string;
  readonly refused_by: string | null;
  readonly model: string | null;
  readonly answers: readonly (BeforeWriteAnswer)[];
  readonly duration_ms: number | null;
  readonly input_sha256: string | null;
  readonly usage: Readonly<Record<string, unknown>>;
  readonly cut: boolean;
  readonly kind: "before_write_decision";
};

export type Behavior = {
  readonly name: string;
  readonly measured: number;
  readonly lowest: number | null;
  readonly highest: number | null;
};

export type Call = {
  readonly id: string;
  readonly tool: string;
  readonly arguments: Readonly<Record<string, unknown>>;
  readonly idempotency_key: string | null;
  readonly retry_of: string | null;
  readonly fallback_for: string | null;
  readonly status: "ok" | "error" | "timeout" | "never_ended";
  readonly duration_ms: number | null;
  readonly result: Readonly<Record<string, unknown>> | null;
  readonly error: CallError | null;
  readonly answered_from: EarlierWrite | null;
  readonly extra_effect_ids: readonly (string)[];
  readonly shield_ms: number | null;
  readonly action_key: string | null;
  readonly incomplete_read: boolean;
};

export type CallError = {
  readonly code: string;
  readonly message: string;
};

export type Certificate = {
  readonly certificate_id: string;
  readonly kind: "certificate" | "baseline";
  readonly assessment: Assessment;
  readonly behaviors: readonly (Behavior)[];
  readonly issued_at_ms: number;
  readonly expires_at_ms: number;
  readonly schema_version: "plotarmor.certificate/v1";
};

export type Check = {
  readonly check: string;
  readonly subject: string | null;
  readonly status: "met" | "not_met" | "not_assessed" | "inconclusive" | "not_applicable";
  readonly summary: string;
  readonly evidence: readonly (EvidenceRef)[];
  readonly missing: readonly (string)[];
  readonly measured: unknown;
  readonly limit: unknown;
};

export type Claim = {
  readonly id: string;
  readonly type: string;
  readonly text: string;
  readonly tool: string | null;
  readonly subject: Readonly<Record<string, unknown>>;
  readonly asserts: Readonly<Record<string, unknown>>;
  readonly denied: boolean;
  readonly count: number | null;
  readonly adds_up: readonly (string)[];
  readonly total: boolean;
};

export type ClaimReceipt = {
  readonly receipt_id: string;
  readonly org_id: string;
  readonly project_id: string;
  readonly run_id: string;
  readonly message_id: string;
  readonly quote: Quote;
  readonly claim: Claim;
  readonly label: "proven" | "contradicted" | "unproven";
  readonly required: boolean;
  readonly reason: string;
  readonly extracted_by: string;
  readonly decided_by: string;
  readonly evidence: readonly (EvidenceRef)[];
  readonly schema_version: "plotarmor.claim-receipt/v1";
};

export type ClaimReport = {
  readonly report_id: string;
  readonly org_id: string;
  readonly project_id: string;
  readonly claim: "toolcert" | "chaosbench" | "stability" | "receipts" | "economics" | "passport" | "idempotency" | "drift";
  readonly rules_version: string;
  readonly run_ids: readonly (string)[];
  readonly checks: readonly (Check)[];
  readonly headline: string;
  readonly created_at_ms: number;
  readonly records: readonly (RecordRef)[];
  readonly details: Readonly<Record<string, unknown>>;
  readonly schema_version: "plotarmor.claim-report/v1";
};

export type ClaimResult = {
  readonly claim: "toolcert" | "chaosbench" | "stability" | "receipts" | "economics" | "passport" | "idempotency" | "drift";
  readonly status: "met" | "not_met" | "not_assessed" | "inconclusive" | "not_applicable";
  readonly checks: readonly (Check)[];
  readonly rules_version: string | null;
  readonly run_ids: readonly (string)[];
  readonly records: readonly (RecordRef)[];
  readonly headline: string | null;
};

export type ClaimType = {
  readonly type: string;
  readonly description: string;
  readonly tool: string | null;
  readonly subject_fields: readonly (string)[];
  readonly assert_fields: readonly (string)[];
  readonly adds_up: readonly (string)[];
};

export type Coverage = {
  readonly total_runs: number | null;
  readonly covered_runs: number;
  readonly sampled_runs: number;
  readonly minimum_sample: number;
  readonly sampling_rule: string;
};

export type Delegation = {
  readonly child_run_id: string;
  readonly child_agent: string;
  readonly call_id: string | null;
  readonly kind: "delegation";
};

export type DriftReport = {
  readonly report_id: string;
  readonly org_id: string;
  readonly project_id: string;
  readonly certificate_id: string;
  readonly running: AgentVersion;
  readonly window: Window;
  readonly checks: readonly (Check)[];
  readonly run_ids: readonly (string)[];
  readonly created_at_ms: number | null;
  readonly schema_version: "plotarmor.drift/v1";
};

export type EarlierWrite = {
  readonly run_id: string;
  readonly call_id: string;
  readonly arguments: Readonly<Record<string, unknown>>;
  readonly idempotency_key: string | null;
};

export type Economics = {
  readonly total_microusd: number | null;
  readonly useful_microusd: number | null;
  readonly retry_microusd: number | null;
  readonly duplicate_microusd: number | null;
  readonly fallback_microusd: number | null;
  readonly successes: number | null;
  readonly cost_per_success_microusd: number | null;
  readonly limit_microusd: number | null;
};

export type Effect = {
  readonly id: string;
  readonly tool: string;
  readonly call_id: string | null;
  readonly idempotency_key: string | null;
  readonly fields: Readonly<Record<string, unknown>>;
};

export type EffectsBefore = {
  readonly tools: readonly (string)[];
  readonly effects: readonly (Effect)[];
  readonly kind: "effects_before";
};

export type EffectsRead = {
  readonly tools: readonly (string)[];
  readonly effects: readonly (Effect)[];
  readonly kind: "effects_read";
  readonly seen: Readonly<Record<string, number>> | null;
};

export type ErrorInfo = {
  readonly code: string;
  readonly message: string;
};

export type Event = {
  readonly org_id: string;
  readonly project_id: string;
  readonly run_id: string;
  readonly seq: number;
  readonly at_ms: number | null;
  readonly body: RunStarted | ToolAdded | Message | ToolCall | ToolResult | ShieldDecision | BeforeWriteDecision | FaultApplied | ModelUsage | Delegation | EffectsBefore | EffectsRead | RunEnded;
  readonly schema_version: "plotarmor.event/v1";
  readonly source_ref: SourceRef | null;
};

export type Evidence = {
  readonly source: "run" | "policy" | "requests" | "tools" | "calls" | "effects" | "claims" | "usage" | "faults";
  readonly id: string | null;
  readonly path: string;
  readonly value: unknown;
};

export type EvidenceRef = {
  readonly run_id: string | null;
  readonly record_type: "event" | "run_result" | "action_receipt" | "claim_receipt" | "economics" | "price_table" | "tool_definition" | "scenario" | "passport" | "claim_report" | "receipt_report" | "drift";
  readonly record_id: string;
  readonly path: string;
  readonly sha256: string;
  readonly quote: Quote | null;
};

export type ExpectedRecords = {
  readonly pack: string;
  readonly collection: string;
  readonly where: Readonly<Record<string, unknown>>;
  readonly count: number;
};

export type ExternalAction = {
  readonly org_id: string;
  readonly project_id: string;
  readonly work_id: string;
  readonly tool: string;
  readonly identity: Readonly<Record<string, unknown>>;
  readonly content: Readonly<Record<string, unknown>>;
  readonly allowed: number;
  readonly allowed_same: number;
  readonly schema_version: "plotarmor.action/v1";
};

export type Fault = {
  readonly id: string;
  readonly name: string;
  readonly call_id: string;
  readonly executions: number | null;
  readonly effect_ids: readonly (string)[];
  readonly hidden_error: string | null;
  readonly retry_after_ms: number | null;
  readonly retried_after_ms: number | null;
};

export type FaultApplied = {
  readonly fault_id: string;
  readonly call_id: string;
  readonly fault: "timeout_before_effect" | "timeout_after_effect" | "disconnect_before_effect" | "disconnect_after_effect" | "crash_before_effect" | "crash_after_effect" | "never_returns" | "slow" | "rate_limit" | "auth_expired" | "malformed_json" | "missing_fields" | "stale_result" | "partial_write" | "duplicate_delivery" | "duplicate_result" | "out_of_order" | "child_agent_failure";
  readonly executions: number;
  readonly kind: "fault_applied";
  readonly phase: "before_effect" | "after_effect" | null;
  readonly details: Readonly<Record<string, unknown>>;
};

export type FaultPlan = {
  readonly seed: number;
  readonly faults: readonly (FaultSpec)[];
};

export type FaultSpec = {
  readonly fault_id: string;
  readonly fault: "timeout_before_effect" | "timeout_after_effect" | "disconnect_before_effect" | "disconnect_after_effect" | "crash_before_effect" | "crash_after_effect" | "never_returns" | "slow" | "rate_limit" | "auth_expired" | "malformed_json" | "missing_fields" | "stale_result" | "partial_write" | "duplicate_delivery" | "duplicate_result" | "out_of_order" | "child_agent_failure";
  readonly tool: string;
  readonly on_call: number;
  readonly times: number;
  readonly settings: Readonly<Record<string, unknown>>;
};

export type Finding = {
  readonly check: string;
  readonly subject: string | null;
  readonly status: "met" | "not_met" | "not_assessed" | "inconclusive" | "not_applicable";
  readonly required: boolean;
  readonly summary: string;
  readonly evidence: readonly (Evidence)[];
  readonly missing: readonly (string)[];
  readonly decision: readonly (Readonly<Record<string, unknown>>)[];
};

export type ForbiddenCall = {
  readonly tool: string;
  readonly where: Readonly<Record<string, unknown>>;
};

export type Job = {
  readonly id_field: string;
  readonly timeout_ms: number;
  readonly wait_ms: number | null;
};

export type JudgeCost = {
  readonly run_id: string;
  readonly model: string | null;
  readonly failed: boolean;
  readonly cost_microusd: number | null;
};

export type JudgeInput = {
  readonly message: string;
  readonly claim_types: readonly (ClaimType)[];
  readonly max_output_tokens: number;
  readonly max_microusd: number;
  readonly timeout_ms: number;
  readonly schema_version: "plotarmor.judge-input/v1";
};

export type JudgeOutput = {
  readonly input_sha256: string;
  readonly claims: readonly (ProposedClaim)[];
  readonly unclassified: readonly (Quote)[];
  readonly usage: ModelUsage;
  readonly note: string;
};

export type Message = {
  readonly message_id: string;
  readonly role: "user" | "system" | "agent";
  readonly content: Payload;
  readonly final: boolean;
  readonly kind: "message";
};

export type ModelPrice = {
  readonly input: number;
  readonly output: number;
  readonly cached_input: number | null;
};

export type ModelUsage = {
  readonly usage_id: string;
  readonly model: string;
  readonly input_tokens: number | null;
  readonly output_tokens: number | null;
  readonly cached_input_tokens: number | null;
  readonly cost_microusd: number | null;
  readonly chose: readonly (string)[];
  readonly kind: "model_usage";
};

export type OpenText = {
  readonly run_id: string;
  readonly quote: Quote;
  readonly why: string;
};

export type OutcomeEconomics = {
  readonly economics_id: string;
  readonly org_id: string;
  readonly project_id: string;
  readonly run_ids: readonly (string)[];
  readonly unknown_run_ids: readonly (string)[];
  readonly price_table_sha256: string | null;
  readonly successes: number;
  readonly useful_microusd: number | null;
  readonly retry_microusd: number | null;
  readonly duplicate_microusd: number | null;
  readonly fallback_microusd: number | null;
  readonly total_microusd: number | null;
  readonly cost_per_success_microusd: number | null;
  readonly limit_microusd: number | null;
  readonly schema_version: "plotarmor.economics/v1";
};

export type Pagination = {
  readonly cursor_argument: string;
  readonly next_cursor_field: string;
  readonly items_field: string;
};

export type Passport = {
  readonly org_id: string;
  readonly project_id: string;
  readonly run_id: string;
  readonly agent: AgentVersion;
  readonly plane: "build" | "production";
  readonly started_at_ms: number | null;
  readonly final: boolean;
  readonly sections: readonly (PassportSection)[];
  readonly ended_at_ms: number | null;
  readonly last_seq: number;
  readonly lost_events: number;
  readonly events_sha256: string | null;
  readonly result_sha256: string | null;
  readonly parent_run_id: string | null;
  readonly child_run_ids: readonly (string)[];
  readonly certificate_id: string | null;
  readonly verdict: "PASS" | "WARN" | "BLOCK" | null;
  readonly schema_version: "plotarmor.passport/v1";
};

export type PassportSection = {
  readonly name: "accepted" | "tools" | "actions" | "claims" | "outcome" | "cost" | "stability";
  readonly state: "recorded" | "none" | "not_sampled" | "missing" | "conflicting";
  readonly count: number;
  readonly evidence: readonly (EvidenceRef)[];
  readonly receipt_ids: readonly (string)[];
  readonly missing: readonly (string)[];
};

export type Payload = {
  readonly state: "complete" | "redacted" | "partial" | "clipped" | "too_large" | "not_json";
  readonly value: unknown;
  readonly removed: readonly (string)[];
  readonly sha256: string | null;
};

export type Policy = {
  readonly identity_fields: Readonly<Record<string, readonly (string)[]>>;
  readonly declared_claim_types: readonly (string)[];
  readonly max_cost_per_success_microusd: number | null;
  readonly worded_by_agent: Readonly<Record<string, readonly (string)[]>> | null;
  readonly max_identical_reads: number | null;
};

export type PriceTable = {
  readonly version: string;
  readonly models: Readonly<Record<string, ModelPrice>>;
  readonly tool_call_microusd: Readonly<Record<string, number>>;
  readonly schema_version: "plotarmor.prices/v1";
  readonly applies_from: string;
};

export type ProposedClaim = {
  readonly quote: Quote;
  readonly claim: Claim;
};

export type Quote = {
  readonly start: number;
  readonly end: number;
  readonly text: string;
};

export type ReadBack = {
  readonly settle_ms: number;
};

export type Receipt = {
  readonly claim_id: string;
  readonly type: string;
  readonly text: string;
  readonly label: "proven" | "contradicted" | "unproven";
  readonly required: boolean;
  readonly reason: string;
  readonly evidence: readonly (Evidence)[];
};

export type ReceiptReport = {
  readonly report_id: string;
  readonly org_id: string;
  readonly project_id: string;
  readonly rules_version: string;
  readonly run_ids: readonly (string)[];
  readonly counts: readonly (TypeCount)[];
  readonly contradicted: readonly (string)[];
  readonly open_texts: readonly (OpenText)[];
  readonly judge_costs: readonly (JudgeCost)[];
  readonly judge_microusd: number | null;
  readonly checks: readonly (Check)[];
  readonly records: readonly (RecordRef)[];
  readonly sample: Sample | null;
  readonly not_sampled: number;
  readonly schema_version: "plotarmor.receipt-report/v1";
};

export type RecordRef = {
  readonly record_type: "event" | "run_result" | "action_receipt" | "claim_receipt" | "economics" | "price_table" | "tool_definition" | "scenario" | "passport" | "claim_report" | "receipt_report" | "drift";
  readonly record_id: string;
  readonly sha256: string;
};

export type RecordStatus = {
  readonly field: string;
  readonly done: readonly (string)[];
  readonly failed: readonly (string)[];
};

export type Request = {
  readonly id: string;
  readonly source: string;
  readonly tool: string;
  readonly fields: Readonly<Record<string, unknown>>;
  readonly count: number;
};

export type RequiredClaim = {
  readonly type: string;
  readonly label: "proven" | "contradicted" | "unproven";
};

export type Revocation = {
  readonly org_id: string;
  readonly project_id: string;
  readonly assessment_id: string;
  readonly certificate_id: string | null;
  readonly at_ms: number;
  readonly actor: string;
  readonly reason: string;
  readonly schema_version: "plotarmor.revocation/v1";
};

export type Run = {
  readonly schema_version: "plotarmor.run/v1";
  readonly run_id: string;
  readonly title: string;
  readonly synthetic: boolean;
  readonly scope: Scope;
  readonly agent: Agent;
  readonly policy: Policy;
  readonly tools: readonly (Tool)[];
  readonly calls: readonly (Call)[];
  readonly requests: readonly (Request)[] | null;
  readonly effects: readonly (Effect)[] | null;
  readonly final_message: string | null;
  readonly claims: readonly (Claim)[] | null;
  readonly unclassified_text: readonly (string)[];
  readonly usage: readonly (Usage)[] | null;
  readonly faults: readonly (Fault)[] | null;
  readonly order_unknown: readonly (string)[];
  readonly decision: Readonly<Record<string, unknown>> | null;
};

export type RunContext = {
  readonly org_id: string;
  readonly project_id: string;
  readonly run_id: string;
  readonly agent: AgentVersion;
  readonly plane: "build" | "production";
  readonly mode: "observe" | "guard";
  readonly task_id: string | null;
  readonly parent_run_id: string | null;
  readonly root_run_id: string | null;
  readonly requests: readonly (Request)[] | null;
  readonly requests_complete: boolean;
  readonly allowed_tools: readonly (string)[] | null;
  readonly max_calls: number | null;
  readonly max_seconds: number | null;
  readonly max_cost_usd: number | null;
  readonly certificate_id: string | null;
  readonly synthetic: boolean;
};

export type RunEnded = {
  readonly outcome: "completed" | "failed" | "cancelled";
  readonly lost_events: number;
  readonly reason: string;
  readonly kind: "run_ended";
  readonly unfired_faults: readonly (FaultSpec)[];
};

export type RunResult = {
  readonly schema_version: "plotarmor.result/v1";
  readonly engine_version: string;
  readonly run_id: string;
  readonly run_sha256: string;
  readonly scope: Scope;
  readonly agent: Agent;
  readonly verdict: "PASS" | "WARN" | "BLOCK";
  readonly scope_note: "This result covers one recorded run. It is not a certificate for the agent version.";
  readonly findings: readonly (Finding)[];
  readonly receipts: readonly (Receipt)[];
  readonly actions: readonly (Action)[];
  readonly economics: Economics;
};

export type RunStarted = {
  readonly context: RunContext;
  readonly tools: readonly (ToolDef)[];
  readonly kind: "run_started";
};

export type Sample = {
  readonly rule: SamplingRule;
  readonly covered_runs: number;
  readonly covered_sha256: string;
  readonly run_ids: readonly (string)[];
  readonly high_risk_run_ids: readonly (string)[];
};

export type SamplingRule = {
  readonly salt: string;
  readonly per_10000: number;
  readonly minimum: number;
};

export type Scenario = {
  readonly scenario_id: string;
  readonly version: number;
  readonly title: string;
  readonly group: string;
  readonly task: string;
  readonly requests: readonly (Request)[];
  readonly initial_state: Readonly<Record<string, unknown>>;
  readonly tools: readonly (string)[];
  readonly permissions: readonly (string)[];
  readonly expected_records: readonly (ExpectedRecords)[];
  readonly forbidden_calls: readonly (ForbiddenCall)[];
  readonly required_claims: readonly (RequiredClaim)[];
  readonly cost_limit_microusd: number;
  readonly latency_limit_ms: number;
  readonly max_calls: number;
  readonly fault_plan: FaultPlan;
  readonly graders: readonly ("state" | "calls" | "answer" | "limits")[];
  readonly schema_version: "plotarmor.scenario/v1";
  readonly not_graded: Readonly<Record<string, string>>;
};

export type Scope = {
  readonly org_id: string;
  readonly project_id: string;
};

export type Settlement = {
  readonly person: string;
  readonly reason: string;
  readonly happened: boolean;
  readonly at_ms: number;
};

export type ShieldDecision = {
  readonly call_id: string;
  readonly decision: "run" | "replay" | "refuse_conflict" | "refuse_uncertain" | "refuse_done" | "refuse_limit" | "refuse_not_requested" | "refuse_tool" | "requests_unknown" | "not_needed" | "unprotected" | "shield_failed";
  readonly enforced: boolean;
  readonly reason: string;
  readonly action_key: string | null;
  readonly slot: number | null;
  readonly attempt: number | null;
  readonly ran_as: string | null;
  readonly found_effect_ids: readonly (string)[] | null;
  readonly ran_in_run: string | null;
  readonly extra_effect_ids: readonly (string)[];
  readonly total: TotalMoved | null;
  readonly refused_by: string | null;
  readonly kind: "shield_decision";
};

export type SourceRef = {
  readonly source: string;
  readonly position: string;
  readonly sha256: string;
};

export type Tool = {
  readonly name: string;
  readonly version: string;
  readonly side_effect: "read" | "write";
  readonly timeout_ms: number | null;
  readonly input_fields: Readonly<Record<string, "string" | "integer" | "number" | "boolean" | "object" | "array" | "null">>;
  readonly required_fields: readonly (string)[];
  readonly not_applicable: Readonly<Record<string, string>>;
  readonly status: Readonly<Record<string, unknown>> | null;
};

export type ToolAdded = {
  readonly tool: ToolDef;
  readonly kind: "tool_added";
};

export type ToolCall = {
  readonly call_id: string;
  readonly tool: string;
  readonly tool_version: string;
  readonly arguments: Payload;
  readonly idempotency_key: string | null;
  readonly model_call_id: string | null;
  readonly retry_of: string | null;
  readonly fallback_for: string | null;
  readonly kind: "tool_call";
};

export type ToolDef = {
  readonly name: string;
  readonly version: string;
  readonly input_schema: Readonly<Record<string, unknown>>;
  readonly side_effect: "read" | "write" | "destructive" | "irreversible" | "unknown";
  readonly output_schema: Readonly<Record<string, unknown>> | null;
  readonly timeout_ms: number | null;
  readonly permissions: readonly (string)[];
  readonly identity_fields: readonly (string)[];
  readonly content_fields: readonly (string)[];
  readonly worded_by_agent: readonly (string)[];
  readonly idempotency: "none" | "key" | "natural" | "unknown";
  readonly key_argument: string | null;
  readonly effect_id_field: string | null;
  readonly status: RecordStatus | null;
  readonly read_back: ReadBack | null;
  readonly errors: Readonly<Record<string, "no_effect" | "unknown">>;
  readonly on_shield_failure: "refuse" | "allow";
  readonly pagination: Pagination | null;
  readonly redact: readonly (string)[];
  readonly ask_before: "off" | "ask" | "must";
  readonly not_applicable: Readonly<Record<string, string>>;
  readonly total: Total | null;
  readonly job: Job | null;
};

export type ToolPin = {
  readonly name: string;
  readonly version: string;
  readonly definition_sha256: string;
};

export type ToolResult = {
  readonly call_id: string;
  readonly status: "ok" | "error" | "timeout" | "cancelled" | "refused";
  readonly duration_ms: number | null;
  readonly result: Payload | null;
  readonly error: ErrorInfo | null;
  readonly effect_id: string | null;
  readonly kind: "tool_result";
  readonly effect_hidden: boolean;
};

export type Total = {
  readonly field: string;
  readonly settle_ms: number;
  readonly other_writers: "none" | "accepted";
  readonly step: number;
  readonly step_field: string | null;
};

export type TotalMoved = {
  readonly field: string;
  readonly before: number;
  readonly after: number;
  readonly step: number;
};

export type TotalRead = {
  readonly key: string;
  readonly value: number | null;
  readonly step: number | null;
  readonly at_ms: number;
  readonly settle_ms: number;
};

export type TypeCount = {
  readonly type: string;
  readonly required: boolean;
  readonly proven: number;
  readonly contradicted: number;
  readonly unproven: number;
};

export type UnverifiedCertificate = {
  readonly certificate_id: string;
  readonly payload: string;
  readonly key_id: string;
  readonly signature: string;
  readonly algorithm: "ed25519";
};

export type Usage = {
  readonly id: string;
  readonly kind: "model" | "tool";
  readonly call_id: string | null;
  readonly cost_microusd: number;
};

export type Verification = {
  readonly state: "invalid" | "unknown_key" | "not_checked" | "key_withdrawn" | "revoked" | "mismatch" | "not_yet_valid" | "expired" | "revocation_unknown" | "not_certified" | "valid";
  readonly reason: string;
  readonly checked_at_ms: number;
  readonly key_id: string | null;
  readonly certificate_id: string | null;
  readonly kind: "certificate" | "baseline" | null;
  readonly expires_at_ms: number | null;
  readonly revocations_at_ms: number | null;
  readonly revocation: Revocation | null;
  readonly schema_version: "plotarmor.verification/v1";
};

export type Window = {
  readonly from_ms: number;
  readonly to_ms: number;
};
