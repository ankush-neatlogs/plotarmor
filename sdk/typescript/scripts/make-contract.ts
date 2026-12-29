// Write src/contract.ts from ../../schemas: `npm run contract`. A test fails when the file is stale.
//
// The web app has a generator too. Its types are for a reader, which gets every key. A writer may
// leave out a key that has a default, and needs the schemas themselves to check what it writes.
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import type { Schema } from "../src/check.ts";

const KNOWN = new Set([
  "$schema", "title", "type", "enum", "anyOf", "items", "properties", "required", "additionalProperties",
  "$ref", "$defs", "pattern", "minimum", "maximum", "minItems", "maxItems", "propertyNames",
]);

function typeOf(schema: Schema): string {
  const unknown = Object.keys(schema).find((key) => !KNOWN.has(key));
  if (unknown) throw new Error(`make-contract.ts does not know the schema keyword "${unknown}"`);
  if (schema.$ref) return schema.$ref.replace("#/$defs/", "");
  if (schema.enum) return schema.enum.map((value) => JSON.stringify(value)).join(" | ");
  if (schema.anyOf) return schema.anyOf.map(typeOf).join(" | ");
  switch (schema.type) {
    case undefined: return "unknown";
    case "null": case "boolean": case "string": return schema.type;
    case "integer": case "number": return "number";
    case "array": return `readonly (${typeOf(schema.items ?? {})})[]`;
    case "object": return schema.properties
      ? record(schema)
      : `Readonly<Record<string, ${typeOf(schema.additionalProperties || {})}>>`;
    default: throw new Error(`make-contract.ts does not know the type "${schema.type}"`);
  }
}

function record(schema: Schema): string {
  const lines = Object.entries(schema.properties ?? {}).map(([name, value]) => {
    // A text with one possible value, such as `kind`, tells the records apart: it is always written.
    const needed = schema.required?.includes(name) || value.enum?.length === 1;
    return `  readonly ${name}${needed ? "" : "?"}: ${typeOf(value)};`;
  });
  return `{\n${lines.join("\n")}\n}`;
}

export function makeContract(folder: string): string {
  const read = (name: string): Schema => JSON.parse(readFileSync(`${folder}/${name}.schema.json`, "utf8"));
  const { $defs, $schema: _, title: __, ...event } = read("event");
  const rule = read("receipt-report").$defs?.SamplingRule;
  if (!$defs || !rule) throw new Error("the schemas of an event and a sampling rule are not where they were");
  const records: Record<string, Schema> = { ...$defs, Event: event, SamplingRule: rule };
  const names = Object.keys(records).sort();
  const types = names.map((name) => `export type ${name} = ${typeOf(records[name]!)};\n`);
  const schemas = names.map((name) => `  ${name}: ${JSON.stringify(records[name])},`);
  return [
    "// Generated from schemas/ by scripts/make-contract.ts. Do not edit it: run `npm run contract`.\n",
    'import type { Schema } from "./check.ts";\n',
    ...types,
    `export const SCHEMAS: Readonly<Record<string, Schema>> = {\n${schemas.join("\n")}\n};\n`,
  ].join("\n");
}

export const FOLDER = fileURLToPath(new URL("../../../schemas", import.meta.url));
export const CONTRACT = fileURLToPath(new URL("../src/contract.ts", import.meta.url));

if (process.argv[1] === fileURLToPath(import.meta.url)) writeFileSync(CONTRACT, makeContract(FOLDER));
