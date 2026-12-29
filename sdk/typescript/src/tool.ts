// What the owner says about a tool. The names are those of the contract, as in Python and in schemas/.
import { check } from "./check.ts";
import type { RecordStatus, ToolDef } from "./contract.ts";
import { type Fields, isJson } from "./payload.ts";

/** All records in the target system that have this identity, such as `{ order_id: "order-1" }`. */
export type ReadBack = (identity: Readonly<Fields>) => readonly object[] | PromiseLike<readonly object[]>;

type Names = string | readonly string[];

/** The Shield settles a write by a total or by the status of its job, and this client has no Shield. */
type Known = Omit<ToolDef, "total" | "job">;

/**
 * `input_schema` is a JSON Schema: JavaScript keeps no types, so nothing can be read from the function.
 * What you leave out is unknown, never a guess, and docs/wrapping-tools.md explains each field.
 */
export type ToolSettings =
  & Partial<Omit<Known, "input_schema" | "read_back" | "identity_fields" | "content_fields" | "redact" | "permissions">>
  & {
    readonly input_schema: Readonly<Fields>;
    readonly identity_fields?: Names;
    readonly content_fields?: Names;
    readonly redact?: Names;
    readonly permissions?: Names;
    /** Lists the records in the target system itself, each with the names of the arguments and `effect_id_field`. */
    readonly read_back?: ReadBack;
    /** How long after a write `read_back` may still miss it. */
    readonly settle_ms?: number;
  };

export type Definition = Required<Omit<Known, "status" | "worded_by_agent">> & {
  readonly status?: RecordStatus | null;
  readonly worded_by_agent?: readonly string[];
};

export type Tool = { readonly definition: Definition; readonly readBack: ReadBack | null };

export const TOOL_CHECKS = ["schema", "auth", "timeout", "pagination", "rate_limits", "errors", "idempotency"];

/** Throws while the program starts, and not during a call, if the settings contradict each other. */
export function describe(settings: ToolSettings, functionName: string): Tool {
  const { read_back: readBack, settle_ms: settleMs, name = functionName, ...given } = settings;
  if (!name) throw new TypeError('the function has no name: armor.tool({ name: "...", ... }, ...)');
  if (settleMs !== undefined && !readBack) throw new TypeError(`${name}: settle_ms needs read_back`);
  const definition: Definition = {
    version: "undeclared",
    side_effect: "unknown",
    output_schema: null,
    timeout_ms: null,
    idempotency: given.key_argument == null ? "unknown" : "key",
    key_argument: null,
    effect_id_field: null,
    errors: {},
    on_shield_failure: "refuse",
    pagination: null,
    not_applicable: {},
    ...given,
    name,
    read_back: readBack ? { settle_ms: settleMs ?? 0 } : null,
    identity_fields: names(given.identity_fields),
    content_fields: names(given.content_fields),
    redact: names(given.redact),
    permissions: names(given.permissions),
  };
  check("ToolDef", definition);
  const found = mistake(definition);
  if (found !== null) throw new TypeError(`${name}: ${found}`);
  if (readBack && !definition.effect_id_field) {
    throw new TypeError(`${name}: read_back needs effect_id_field, the name of the field that holds the id of a record`);
  }
  // A later change to the settings must not change what is on record.
  return { definition: JSON.parse(JSON.stringify(definition)), readBack: readBack ?? null };
}

function names(given: Names | undefined): readonly string[] {
  return given === undefined ? [] : typeof given === "string" ? [given] : [...given];
}

/** The rules between fields that `ToolDef.validate` has in Python. It would refuse the whole run. */
function mistake(tool: Definition): string | null {
  for (const schema of [tool.input_schema, tool.output_schema]) {
    if (schema && !isJson(schema)) return "a schema must be plain JSON Schema, not an object of a library";
  }
  if (tool.input_schema.type !== "object") return 'input_schema.type must be "object"';
  const properties = tool.input_schema.properties ?? {};
  if (typeof properties !== "object" || Array.isArray(properties)) return "input_schema.properties must be an object";
  const named = [...tool.identity_fields, ...tool.content_fields];
  if (new Set(named).size !== named.length) return "a field may appear once in identity_fields and content_fields";
  for (const field of tool.key_argument === null ? named : [...named, tool.key_argument]) {
    if (!Object.hasOwn(properties, field)) return `${JSON.stringify(field)} is not one of the properties of input_schema`;
  }
  if ((tool.key_argument !== null) !== (tool.idempotency === "key")) return 'key_argument goes together with idempotency "key"';
  for (const field of tool.worded_by_agent ?? []) {
    if (!Object.hasOwn(properties, field)) return `${JSON.stringify(field)} is not one of the properties of input_schema`;
    if (tool.identity_fields.includes(field) && tool.identity_fields.length === 1) {
      return `worded_by_agent must leave an identity field exact: ${JSON.stringify(field)} is the only one`;
    }
    if ((properties as Record<string, any>)[field]?.type !== "string") {
      return `worded_by_agent field ${JSON.stringify(field)} must have a string schema`;
    }
  }
  if (new Set(tool.worded_by_agent ?? []).size !== (tool.worded_by_agent ?? []).length) {
    return "worded_by_agent may list each field only once";
  }
  if (tool.identity_fields.length > 0 && tool.identity_fields.every((field) => tool.worded_by_agent?.includes(field))) {
    return "worded_by_agent must leave at least one identity field exact";
  }

  if (tool.key_argument !== null && named.includes(tool.key_argument)) {
    return "key_argument cannot be an identity or content field: the agent makes it up";
  }
  const identified = tool.identity_fields.length > 0;
  if (named.length && !identified) return "content_fields needs identity_fields";
  if (identified && tool.side_effect === "read") return "identity_fields: a read has no action to identify";
  if (identified && tool.timeout_ms === null) {
    return "identity_fields needs timeout_ms, the longest time that one call can still be writing, such as 30_000";
  }
  if (tool.read_back && !identified) return "read_back needs identity_fields";
  const unknown = Object.keys(tool.not_applicable).find((name) => !TOOL_CHECKS.includes(name));
  if (unknown !== undefined) return `not_applicable names ${JSON.stringify(unknown)}, which is none of ${TOOL_CHECKS.join(", ")}`;
  if (tool.side_effect !== "read" && "idempotency" in tool.not_applicable) {
    return "not_applicable: idempotency always applies to a tool that may write";
  }
  return null;
}
