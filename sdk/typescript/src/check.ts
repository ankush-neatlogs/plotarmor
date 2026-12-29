// Checks a record against the JSON Schema of the contract before it is stored.
//
// Python refuses a whole run if one of its events is not valid. So an event that is not valid is
// never written here: it is counted as lost, and the rest of the run stays readable.
import { SCHEMAS } from "./contract.ts";

/** The part of JSON Schema that the files in schemas/ use. */
export type Schema = {
  readonly $schema?: string;
  readonly title?: string;
  readonly type?: string;
  readonly enum?: readonly unknown[];
  readonly anyOf?: readonly Schema[];
  readonly items?: Schema;
  readonly properties?: Readonly<Record<string, Schema>>;
  readonly required?: readonly string[];
  readonly additionalProperties?: false | Schema;
  readonly propertyNames?: Schema;
  readonly pattern?: string;
  readonly minimum?: number;
  readonly maximum?: number;
  readonly minItems?: number;
  readonly maxItems?: number;
  readonly $ref?: string;
  readonly $defs?: Readonly<Record<string, Schema>>;
};

const patterns = new Map<string, RegExp>();

/** The message has the place of a mistake, and never a value, so it can be logged. */
export class Invalid extends TypeError {}

/** Throws `Invalid` if `value` is not a valid record. */
export function check(name: string, value: unknown): void {
  const found = problem(SCHEMAS[name]!, value, name);
  if (found !== null) throw new Invalid(found);
}

function problem(schema: Schema, value: unknown, where: string): string | null {
  if (schema.$ref) {
    const found = problem(SCHEMAS[schema.$ref.replace("#/$defs/", "")]!, value, where);
    if (found !== null) return found;
  }
  if (schema.enum && !schema.enum.includes(value)) return `${where} must be one of ${schema.enum.join(", ")}`;
  if (schema.anyOf) return anyOf(schema.anyOf, value, where);
  if (typeof value === "string") {
    if (schema.type && schema.type !== "string") return `${where} must be of the type ${schema.type}`;
    if (!value.isWellFormed()) return `${where} is not valid Unicode`;
    return schema.pattern && !matches(schema.pattern, value) ? `${where} is blank or has a wrong form` : null;
  }
  if (typeof value === "number") {
    if (schema.type && !(schema.type === "integer" ? Number.isInteger(value) : schema.type === "number")) {
      return `${where} must be of the type ${schema.type}`;
    }
    const inside = Number.isFinite(value) && value >= (schema.minimum ?? -Infinity) && value <= (schema.maximum ?? Infinity);
    return inside ? null : `${where} must be from ${schema.minimum ?? "any"} to ${schema.maximum ?? "any"}`;
  }
  if (Array.isArray(value)) return list(schema, value, where);
  if (typeof value === "object" && value !== null) return object(schema, value as Record<string, unknown>, where);
  const type = value === null ? "null" : typeof value;
  if (type !== "null" && type !== "boolean") return `${where} is missing or has no JSON form`;
  return schema.type && schema.type !== type ? `${where} must be of the type ${schema.type}` : null;
}

function anyOf(options: readonly Schema[], value: unknown, where: string): string | null {
  // The kind says which record was meant, so the message can be about that one.
  const kind = (value as { kind?: unknown } | null)?.kind;
  const meant = options.find((option) => {
    const named = option.$ref ? SCHEMAS[option.$ref.replace("#/$defs/", "")]?.properties?.kind : undefined;
    return kind !== undefined && named?.enum?.includes(kind);
  });
  if (meant) return problem(meant, value, where);
  let first: string | null = null;
  for (const option of options) {
    const found = problem(option, value, where);
    if (found === null) return null;
    first ??= found;
  }
  return first;
}

function list(schema: Schema, value: readonly unknown[], where: string): string | null {
  if (schema.type && schema.type !== "array") return `${where} must be of the type ${schema.type}`;
  if (value.length < (schema.minItems ?? 0) || value.length > (schema.maxItems ?? Infinity)) {
    return `${where} has a wrong number of items`;
  }
  for (const [i, item] of value.entries()) {
    const found = problem(schema.items ?? {}, item, `${where}[${i}]`);
    if (found !== null) return found;
  }
  return null;
}

function object(schema: Schema, value: Record<string, unknown>, where: string): string | null {
  if (schema.type && schema.type !== "object") return `${where} must be of the type ${schema.type}`;
  const missing = schema.required?.find((name) => value[name] === undefined);
  if (missing !== undefined) return `${where}.${missing} is missing`;
  for (const [name, item] of Object.entries(value)) {
    if (item === undefined) continue; // it is not written either
    const known = Object.hasOwn(schema.properties ?? {}, name) ? schema.properties![name] : undefined;
    if (known === undefined && schema.additionalProperties === false) return `${where} has no field ${JSON.stringify(name)}`;
    const found = problem(schema.propertyNames ?? {}, name, `a name in ${where}`)
      ?? problem(known ?? (schema.additionalProperties || {}), item, `${where}.${name}`);
    if (found !== null) return found;
  }
  return null;
}

function matches(pattern: string, value: string): boolean {
  let made = patterns.get(pattern);
  if (!made) patterns.set(pattern, (made = new RegExp(pattern, "u")));
  return made.test(value);
}
