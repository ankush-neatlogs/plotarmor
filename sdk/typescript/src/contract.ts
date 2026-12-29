// Generated from schemas/ by scripts/make-contract.ts. Do not edit it: run `npm run contract`.

import type { Schema } from "./check.ts";

export type AgentVersion = {
  readonly name: string;
  readonly version: string;
  readonly model?: string | null;
  readonly provider?: string | null;
  readonly prompt_sha256?: string | null;
  readonly config_sha256?: string | null;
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
  readonly refused_by?: string | null;
  readonly model?: string | null;
  readonly answers?: readonly (BeforeWriteAnswer)[];
  readonly duration_ms?: number | null;
  readonly input_sha256?: string | null;
  readonly usage?: Readonly<Record<string, unknown>>;
  readonly cut?: boolean;
  readonly kind: "before_write_decision";
};

export type Delegation = {
  readonly child_run_id: string;
  readonly child_agent: string;
  readonly call_id?: string | null;
  readonly kind: "delegation";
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
  readonly seen?: Readonly<Record<string, number>> | null;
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
  readonly source_ref?: SourceRef | null;
};

export type FaultApplied = {
  readonly fault_id: string;
  readonly call_id: string;
  readonly fault: "timeout_before_effect" | "timeout_after_effect" | "disconnect_before_effect" | "disconnect_after_effect" | "crash_before_effect" | "crash_after_effect" | "never_returns" | "slow" | "rate_limit" | "auth_expired" | "malformed_json" | "missing_fields" | "stale_result" | "partial_write" | "duplicate_delivery" | "duplicate_result" | "out_of_order" | "child_agent_failure";
  readonly executions: number;
  readonly kind: "fault_applied";
  readonly phase?: "before_effect" | "after_effect" | null;
  readonly details?: Readonly<Record<string, unknown>>;
};

export type FaultSpec = {
  readonly fault_id: string;
  readonly fault: "timeout_before_effect" | "timeout_after_effect" | "disconnect_before_effect" | "disconnect_after_effect" | "crash_before_effect" | "crash_after_effect" | "never_returns" | "slow" | "rate_limit" | "auth_expired" | "malformed_json" | "missing_fields" | "stale_result" | "partial_write" | "duplicate_delivery" | "duplicate_result" | "out_of_order" | "child_agent_failure";
  readonly tool: string;
  readonly on_call?: number;
  readonly times?: number;
  readonly settings?: Readonly<Record<string, unknown>>;
};

export type Job = {
  readonly id_field: string;
  readonly timeout_ms: number;
  readonly wait_ms?: number | null;
};

export type Message = {
  readonly message_id: string;
  readonly role: "user" | "system" | "agent";
  readonly content: Payload;
  readonly final?: boolean;
  readonly kind: "message";
};

export type ModelUsage = {
  readonly usage_id: string;
  readonly model: string;
  readonly input_tokens?: number | null;
  readonly output_tokens?: number | null;
  readonly cached_input_tokens?: number | null;
  readonly cost_microusd?: number | null;
  readonly chose?: readonly (string)[];
  readonly kind: "model_usage";
};

export type Pagination = {
  readonly cursor_argument: string;
  readonly next_cursor_field: string;
  readonly items_field: string;
};

export type Payload = {
  readonly state: "complete" | "redacted" | "partial" | "clipped" | "too_large" | "not_json";
  readonly value: unknown;
  readonly removed?: readonly (string)[];
  readonly sha256?: string | null;
};

export type ReadBack = {
  readonly settle_ms: number;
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

export type RunContext = {
  readonly org_id: string;
  readonly project_id: string;
  readonly run_id: string;
  readonly agent: AgentVersion;
  readonly plane: "build" | "production";
  readonly mode: "observe" | "guard";
  readonly task_id?: string | null;
  readonly parent_run_id?: string | null;
  readonly root_run_id?: string | null;
  readonly requests?: readonly (Request)[] | null;
  readonly requests_complete?: boolean;
  readonly allowed_tools?: readonly (string)[] | null;
  readonly max_calls?: number | null;
  readonly max_seconds?: number | null;
  readonly max_cost_usd?: number | null;
  readonly certificate_id?: string | null;
  readonly synthetic?: boolean;
};

export type RunEnded = {
  readonly outcome: "completed" | "failed" | "cancelled";
  readonly lost_events?: number;
  readonly reason?: string;
  readonly kind: "run_ended";
  readonly unfired_faults?: readonly (FaultSpec)[];
};

export type RunStarted = {
  readonly context: RunContext;
  readonly tools: readonly (ToolDef)[];
  readonly kind: "run_started";
};

export type SamplingRule = {
  readonly salt: string;
  readonly per_10000: number;
  readonly minimum: number;
};

export type ShieldDecision = {
  readonly call_id: string;
  readonly decision: "run" | "replay" | "refuse_conflict" | "refuse_uncertain" | "refuse_done" | "refuse_limit" | "refuse_not_requested" | "refuse_tool" | "requests_unknown" | "not_needed" | "unprotected" | "shield_failed";
  readonly enforced: boolean;
  readonly reason: string;
  readonly action_key?: string | null;
  readonly slot?: number | null;
  readonly attempt?: number | null;
  readonly ran_as?: string | null;
  readonly found_effect_ids?: readonly (string)[] | null;
  readonly ran_in_run?: string | null;
  readonly extra_effect_ids?: readonly (string)[];
  readonly total?: TotalMoved | null;
  readonly refused_by?: string | null;
  readonly kind: "shield_decision";
};

export type SourceRef = {
  readonly source: string;
  readonly position: string;
  readonly sha256: string;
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
  readonly idempotency_key?: string | null;
  readonly model_call_id?: string | null;
  readonly retry_of?: string | null;
  readonly fallback_for?: string | null;
  readonly kind: "tool_call";
};

export type ToolDef = {
  readonly name: string;
  readonly version: string;
  readonly input_schema: Readonly<Record<string, unknown>>;
  readonly side_effect: "read" | "write" | "destructive" | "irreversible" | "unknown";
  readonly output_schema?: Readonly<Record<string, unknown>> | null;
  readonly timeout_ms?: number | null;
  readonly permissions?: readonly (string)[];
  readonly identity_fields?: readonly (string)[];
  readonly content_fields?: readonly (string)[];
  readonly worded_by_agent?: readonly (string)[];
  readonly idempotency?: "none" | "key" | "natural" | "unknown";
  readonly key_argument?: string | null;
  readonly effect_id_field?: string | null;
  readonly status?: RecordStatus | null;
  readonly read_back?: ReadBack | null;
  readonly errors?: Readonly<Record<string, "no_effect" | "unknown">>;
  readonly on_shield_failure?: "refuse" | "allow";
  readonly pagination?: Pagination | null;
  readonly redact?: readonly (string)[];
  readonly ask_before?: "off" | "ask" | "must";
  readonly not_applicable?: Readonly<Record<string, string>>;
  readonly total?: Total | null;
  readonly job?: Job | null;
};

export type ToolResult = {
  readonly call_id: string;
  readonly status: "ok" | "error" | "timeout" | "cancelled" | "refused";
  readonly duration_ms: number | null;
  readonly result?: Payload | null;
  readonly error?: ErrorInfo | null;
  readonly effect_id?: string | null;
  readonly kind: "tool_result";
  readonly effect_hidden?: boolean;
};

export type Total = {
  readonly field: string;
  readonly settle_ms: number;
  readonly other_writers: "none" | "accepted";
  readonly step?: number;
  readonly step_field?: string | null;
};

export type TotalMoved = {
  readonly field: string;
  readonly before: number;
  readonly after: number;
  readonly step: number;
};

export const SCHEMAS: Readonly<Record<string, Schema>> = {
  AgentVersion: {"type":"object","additionalProperties":false,"properties":{"name":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"version":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"model":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"provider":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"prompt_sha256":{"anyOf":[{"type":"string","pattern":"^(?:[0-9a-f]{64})$"},{"type":"null"}]},"config_sha256":{"anyOf":[{"type":"string","pattern":"^(?:[0-9a-f]{64})$"},{"type":"null"}]}},"required":["name","version"]},
  BeforeWriteAnswer: {"type":"object","additionalProperties":false,"properties":{"question":{"type":"string"},"answer":{"type":"boolean"},"probability":{"type":"number"}},"required":["question","answer","probability"]},
  BeforeWriteDecision: {"type":"object","additionalProperties":false,"properties":{"call_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"outcome":{"enum":["not_asked","passed","marked","held","failed"]},"enforced":{"type":"boolean"},"reason":{"type":"string"},"refused_by":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"model":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"answers":{"type":"array","items":{"$ref":"#/$defs/BeforeWriteAnswer"}},"duration_ms":{"anyOf":[{"type":"integer","minimum":0,"maximum":9007199254740991},{"type":"null"}]},"input_sha256":{"anyOf":[{"type":"string","pattern":"^(?:[0-9a-f]{64})$"},{"type":"null"}]},"usage":{"type":"object","propertyNames":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"additionalProperties":{}},"cut":{"type":"boolean"},"kind":{"enum":["before_write_decision"]}},"required":["call_id","outcome","enforced","reason"]},
  Delegation: {"type":"object","additionalProperties":false,"properties":{"child_run_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"child_agent":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"call_id":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"kind":{"enum":["delegation"]}},"required":["child_run_id","child_agent"]},
  Effect: {"type":"object","additionalProperties":false,"properties":{"id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"tool":{"type":"string","pattern":"^(?:[A-Za-z0-9_-]+)$"},"call_id":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"idempotency_key":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"fields":{"type":"object","propertyNames":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"additionalProperties":{}}},"required":["id","tool","call_id","idempotency_key","fields"]},
  EffectsBefore: {"type":"object","additionalProperties":false,"properties":{"tools":{"type":"array","items":{"type":"string","pattern":"^(?:[A-Za-z0-9_-]{1,128})$"}},"effects":{"type":"array","items":{"$ref":"#/$defs/Effect"}},"kind":{"enum":["effects_before"]}},"required":["tools","effects"]},
  EffectsRead: {"type":"object","additionalProperties":false,"properties":{"tools":{"type":"array","items":{"type":"string","pattern":"^(?:[A-Za-z0-9_-]{1,128})$"}},"effects":{"type":"array","items":{"$ref":"#/$defs/Effect"}},"kind":{"enum":["effects_read"]},"seen":{"anyOf":[{"type":"object","propertyNames":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"additionalProperties":{"type":"integer","minimum":1,"maximum":9007199254740991}},{"type":"null"}]}},"required":["tools","effects"]},
  ErrorInfo: {"type":"object","additionalProperties":false,"properties":{"code":{"type":"string"},"message":{"type":"string"}},"required":["code","message"]},
  Event: {"type":"object","additionalProperties":false,"properties":{"org_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"project_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"run_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"seq":{"type":"integer","minimum":1,"maximum":9007199254740991},"at_ms":{"anyOf":[{"type":"integer","minimum":0,"maximum":9007199254740991},{"type":"null"}]},"body":{"anyOf":[{"$ref":"#/$defs/RunStarted","required":["kind"]},{"$ref":"#/$defs/ToolAdded","required":["kind"]},{"$ref":"#/$defs/Message","required":["kind"]},{"$ref":"#/$defs/ToolCall","required":["kind"]},{"$ref":"#/$defs/ToolResult","required":["kind"]},{"$ref":"#/$defs/ShieldDecision","required":["kind"]},{"$ref":"#/$defs/BeforeWriteDecision","required":["kind"]},{"$ref":"#/$defs/FaultApplied","required":["kind"]},{"$ref":"#/$defs/ModelUsage","required":["kind"]},{"$ref":"#/$defs/Delegation","required":["kind"]},{"$ref":"#/$defs/EffectsBefore","required":["kind"]},{"$ref":"#/$defs/EffectsRead","required":["kind"]},{"$ref":"#/$defs/RunEnded","required":["kind"]}]},"schema_version":{"enum":["plotarmor.event/v1"]},"source_ref":{"anyOf":[{"$ref":"#/$defs/SourceRef"},{"type":"null"}]}},"required":["org_id","project_id","run_id","seq","at_ms","body"]},
  FaultApplied: {"type":"object","additionalProperties":false,"properties":{"fault_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"call_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"fault":{"enum":["timeout_before_effect","timeout_after_effect","disconnect_before_effect","disconnect_after_effect","crash_before_effect","crash_after_effect","never_returns","slow","rate_limit","auth_expired","malformed_json","missing_fields","stale_result","partial_write","duplicate_delivery","duplicate_result","out_of_order","child_agent_failure"]},"executions":{"type":"integer","minimum":0,"maximum":9007199254740991},"kind":{"enum":["fault_applied"]},"phase":{"anyOf":[{"enum":["before_effect","after_effect"]},{"type":"null"}]},"details":{"type":"object","propertyNames":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"additionalProperties":{}}},"required":["fault_id","call_id","fault","executions"]},
  FaultSpec: {"type":"object","additionalProperties":false,"properties":{"fault_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"fault":{"enum":["timeout_before_effect","timeout_after_effect","disconnect_before_effect","disconnect_after_effect","crash_before_effect","crash_after_effect","never_returns","slow","rate_limit","auth_expired","malformed_json","missing_fields","stale_result","partial_write","duplicate_delivery","duplicate_result","out_of_order","child_agent_failure"]},"tool":{"type":"string","pattern":"^(?:[A-Za-z0-9_-]{1,128})$"},"on_call":{"type":"integer","minimum":1,"maximum":9007199254740991},"times":{"type":"integer","minimum":1,"maximum":9007199254740991},"settings":{"type":"object","propertyNames":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"additionalProperties":{}}},"required":["fault_id","fault","tool"]},
  Job: {"type":"object","additionalProperties":false,"properties":{"id_field":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"timeout_ms":{"type":"integer","minimum":1,"maximum":9007199254740991},"wait_ms":{"anyOf":[{"type":"integer","minimum":0,"maximum":9007199254740991},{"type":"null"}]}},"required":["id_field","timeout_ms"]},
  Message: {"type":"object","additionalProperties":false,"properties":{"message_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"role":{"enum":["user","system","agent"]},"content":{"$ref":"#/$defs/Payload"},"final":{"type":"boolean"},"kind":{"enum":["message"]}},"required":["message_id","role","content"]},
  ModelUsage: {"type":"object","additionalProperties":false,"properties":{"usage_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"model":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"input_tokens":{"anyOf":[{"type":"integer","minimum":0,"maximum":9007199254740991},{"type":"null"}]},"output_tokens":{"anyOf":[{"type":"integer","minimum":0,"maximum":9007199254740991},{"type":"null"}]},"cached_input_tokens":{"anyOf":[{"type":"integer","minimum":0,"maximum":9007199254740991},{"type":"null"}]},"cost_microusd":{"anyOf":[{"type":"integer","minimum":0,"maximum":9007199254740991},{"type":"null"}]},"chose":{"type":"array","items":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},"kind":{"enum":["model_usage"]}},"required":["usage_id","model"]},
  Pagination: {"type":"object","additionalProperties":false,"properties":{"cursor_argument":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"next_cursor_field":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"items_field":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},"required":["cursor_argument","next_cursor_field","items_field"]},
  Payload: {"type":"object","additionalProperties":false,"properties":{"state":{"enum":["complete","redacted","partial","clipped","too_large","not_json"]},"value":{},"removed":{"type":"array","items":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},"sha256":{"anyOf":[{"type":"string","pattern":"^(?:[0-9a-f]{64})$"},{"type":"null"}]}},"required":["state","value"]},
  ReadBack: {"type":"object","additionalProperties":false,"properties":{"settle_ms":{"type":"integer","minimum":0,"maximum":9007199254740991}},"required":["settle_ms"]},
  RecordStatus: {"type":"object","additionalProperties":false,"properties":{"field":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"done":{"type":"array","items":{"type":"string"}},"failed":{"type":"array","items":{"type":"string"}}},"required":["field","done","failed"]},
  Request: {"type":"object","additionalProperties":false,"properties":{"id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"source":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"tool":{"type":"string","pattern":"^(?:[A-Za-z0-9_-]+)$"},"fields":{"type":"object","propertyNames":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"additionalProperties":{}},"count":{"type":"integer","minimum":1,"maximum":9007199254740991}},"required":["id","source","tool","fields","count"]},
  RunContext: {"type":"object","additionalProperties":false,"properties":{"org_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"project_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"run_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"agent":{"$ref":"#/$defs/AgentVersion"},"plane":{"enum":["build","production"]},"mode":{"enum":["observe","guard"]},"task_id":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"parent_run_id":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"root_run_id":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"requests":{"anyOf":[{"type":"array","items":{"$ref":"#/$defs/Request"}},{"type":"null"}]},"requests_complete":{"type":"boolean"},"allowed_tools":{"anyOf":[{"type":"array","items":{"type":"string","pattern":"^(?:[A-Za-z0-9_-]{1,128})$"}},{"type":"null"}]},"max_calls":{"anyOf":[{"type":"integer","minimum":0,"maximum":9007199254740991},{"type":"null"}]},"max_seconds":{"anyOf":[{"type":"number"},{"type":"null"}]},"max_cost_usd":{"anyOf":[{"type":"number"},{"type":"null"}]},"certificate_id":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"synthetic":{"type":"boolean"}},"required":["org_id","project_id","run_id","agent","plane","mode"]},
  RunEnded: {"type":"object","additionalProperties":false,"properties":{"outcome":{"enum":["completed","failed","cancelled"]},"lost_events":{"type":"integer","minimum":0,"maximum":9007199254740991},"reason":{"type":"string"},"kind":{"enum":["run_ended"]},"unfired_faults":{"type":"array","items":{"$ref":"#/$defs/FaultSpec"}}},"required":["outcome"]},
  RunStarted: {"type":"object","additionalProperties":false,"properties":{"context":{"$ref":"#/$defs/RunContext"},"tools":{"type":"array","items":{"$ref":"#/$defs/ToolDef"}},"kind":{"enum":["run_started"]}},"required":["context","tools"]},
  SamplingRule: {"type":"object","additionalProperties":false,"properties":{"salt":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"per_10000":{"type":"integer","minimum":0,"maximum":9007199254740991},"minimum":{"type":"integer","minimum":1,"maximum":9007199254740991}},"required":["salt","per_10000","minimum"]},
  ShieldDecision: {"type":"object","additionalProperties":false,"properties":{"call_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"decision":{"enum":["run","replay","refuse_conflict","refuse_uncertain","refuse_done","refuse_limit","refuse_not_requested","refuse_tool","requests_unknown","not_needed","unprotected","shield_failed"]},"enforced":{"type":"boolean"},"reason":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"action_key":{"anyOf":[{"type":"string","pattern":"^(?:[0-9a-f]{64})$"},{"type":"null"}]},"slot":{"anyOf":[{"type":"integer","minimum":1,"maximum":9007199254740991},{"type":"null"}]},"attempt":{"anyOf":[{"type":"integer","minimum":1,"maximum":9007199254740991},{"type":"null"}]},"ran_as":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"found_effect_ids":{"anyOf":[{"type":"array","items":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},{"type":"null"}]},"ran_in_run":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"extra_effect_ids":{"type":"array","items":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},"total":{"anyOf":[{"$ref":"#/$defs/TotalMoved"},{"type":"null"}]},"refused_by":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"kind":{"enum":["shield_decision"]}},"required":["call_id","decision","enforced","reason"]},
  SourceRef: {"type":"object","additionalProperties":false,"properties":{"source":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"position":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"sha256":{"type":"string","pattern":"^(?:[0-9a-f]{64})$"}},"required":["source","position","sha256"]},
  ToolAdded: {"type":"object","additionalProperties":false,"properties":{"tool":{"$ref":"#/$defs/ToolDef"},"kind":{"enum":["tool_added"]}},"required":["tool"]},
  ToolCall: {"type":"object","additionalProperties":false,"properties":{"call_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"tool":{"type":"string","pattern":"^(?:[A-Za-z0-9_-]{1,128})$"},"tool_version":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"arguments":{"$ref":"#/$defs/Payload"},"idempotency_key":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"model_call_id":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"retry_of":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"fallback_for":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"kind":{"enum":["tool_call"]}},"required":["call_id","tool","tool_version","arguments"]},
  ToolDef: {"type":"object","additionalProperties":false,"properties":{"name":{"type":"string","pattern":"^(?:[A-Za-z0-9_-]{1,128})$"},"version":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"input_schema":{"type":"object","propertyNames":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"additionalProperties":{}},"side_effect":{"enum":["read","write","destructive","irreversible","unknown"]},"output_schema":{"anyOf":[{"type":"object","propertyNames":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"additionalProperties":{}},{"type":"null"}]},"timeout_ms":{"anyOf":[{"type":"integer","minimum":1,"maximum":9007199254740991},{"type":"null"}]},"permissions":{"type":"array","items":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},"identity_fields":{"type":"array","items":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},"content_fields":{"type":"array","items":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},"worded_by_agent":{"type":"array","items":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},"idempotency":{"enum":["none","key","natural","unknown"]},"key_argument":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"effect_id_field":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"status":{"anyOf":[{"$ref":"#/$defs/RecordStatus"},{"type":"null"}]},"read_back":{"anyOf":[{"$ref":"#/$defs/ReadBack"},{"type":"null"}]},"errors":{"type":"object","propertyNames":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"additionalProperties":{"enum":["no_effect","unknown"]}},"on_shield_failure":{"enum":["refuse","allow"]},"pagination":{"anyOf":[{"$ref":"#/$defs/Pagination"},{"type":"null"}]},"redact":{"type":"array","items":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},"ask_before":{"enum":["off","ask","must"]},"not_applicable":{"type":"object","propertyNames":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"additionalProperties":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"}},"total":{"anyOf":[{"$ref":"#/$defs/Total"},{"type":"null"}]},"job":{"anyOf":[{"$ref":"#/$defs/Job"},{"type":"null"}]}},"required":["name","version","input_schema","side_effect"]},
  ToolResult: {"type":"object","additionalProperties":false,"properties":{"call_id":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"status":{"enum":["ok","error","timeout","cancelled","refused"]},"duration_ms":{"anyOf":[{"type":"integer","minimum":0,"maximum":9007199254740991},{"type":"null"}]},"result":{"anyOf":[{"$ref":"#/$defs/Payload"},{"type":"null"}]},"error":{"anyOf":[{"$ref":"#/$defs/ErrorInfo"},{"type":"null"}]},"effect_id":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]},"kind":{"enum":["tool_result"]},"effect_hidden":{"type":"boolean"}},"required":["call_id","status","duration_ms"]},
  Total: {"type":"object","additionalProperties":false,"properties":{"field":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"settle_ms":{"type":"integer","minimum":0,"maximum":9007199254740991},"other_writers":{"enum":["none","accepted"]},"step":{"type":"number"},"step_field":{"anyOf":[{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},{"type":"null"}]}},"required":["field","settle_ms","other_writers"]},
  TotalMoved: {"type":"object","additionalProperties":false,"properties":{"field":{"type":"string","pattern":"[^\\s\\u001c-\\u001f\\u0085\\ufeff]"},"before":{"type":"number"},"after":{"type":"number"},"step":{"type":"number"}},"required":["field","before","after","step"]},
};
