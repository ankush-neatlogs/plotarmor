// Write src/api/types.ts from ../schemas. `npm run types`. A test fails when the file is stale.
//
// The schemas use a small, regular part of JSON Schema, so this needs no library. A keyword that it
// does not know stops it, because a wrong type is worse than none.
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

type Schema = {
  title?: string;
  type?: string;
  enum?: (string | number)[];
  anyOf?: Schema[];
  items?: Schema;
  properties?: Record<string, Schema>;
  required?: string[];
  additionalProperties?: false | Schema;
  $ref?: string;
  $defs?: Record<string, Schema>;
};

const KNOWN = new Set([
  "$schema", "title", "type", "enum", "anyOf", "items", "properties", "required", "additionalProperties",
  "$ref", "$defs", "pattern", "minimum", "maximum", "minItems", "maxItems", "propertyNames",
]);

function typeOf(schema: Schema): string {
  const unknown = Object.keys(schema).find((key) => !KNOWN.has(key));
  if (unknown) throw new Error(`make-types.ts does not know the schema keyword "${unknown}"`);
  if (schema.$ref) return schema.$ref.replace("#/$defs/", "");
  if (schema.enum) return schema.enum.map((value) => JSON.stringify(value)).join(" | ");
  if (schema.anyOf) return schema.anyOf.map(typeOf).join(" | ");
  switch (schema.type) {
    case undefined: return "unknown";
    case "null": case "boolean": case "string": return schema.type;
    case "integer": case "number": return "number";
    case "array": return `readonly (${typeOf(schema.items ?? {})})[]`;
    case "object":
      return schema.properties ? record(schema) : `Readonly<Record<string, ${typeOf(schema.additionalProperties || {})}>>`;
    default: throw new Error(`make-types.ts does not know the type "${schema.type}"`);
  }
}

// The service writes every key, also those with a default, so a reader can count on all of them.
function record(schema: Schema): string {
  const lines = Object.entries(schema.properties ?? {}).map(([name, value]) => `  readonly ${name}: ${typeOf(value)};`);
  return `{\n${lines.join("\n")}\n}`;
}

export function makeTypes(folder: string): string {
  const found = new Map<string, string>();
  const add = (name: string, schema: Schema) => {
    const text = typeOf(schema);
    if (found.has(name) && found.get(name) !== text) throw new Error(`Two schemas define ${name} in different ways`);
    found.set(name, text);
  };
  // Written by hand for `plotarmor compare`. The page never reads these files.
  const others = ["compare-scenario.schema.json", "pull-request-result.schema.json"];
  for (const file of readdirSync(folder).filter((name) => name.endsWith(".schema.json") && !others.includes(name)).sort()) {
    const schema: Schema = JSON.parse(readFileSync(`${folder}/${file}`, "utf8"));
    for (const [name, value] of Object.entries(schema.$defs ?? {})) add(name, value);
    const { $defs: _, ...body } = schema;
    add(schema.title!, body);
  }
  const types = [...found].sort(([a], [b]) => (a < b ? -1 : 1)).map(([name, text]) => `export type ${name} = ${text};\n`);
  return `// Generated from ../schemas by scripts/make-types.ts. Do not edit it: run \`npm run types\`.\n\n${types.join("\n")}`;
}

export const SCHEMAS = fileURLToPath(new URL("../../schemas", import.meta.url));
export const TYPES = fileURLToPath(new URL("../src/api/types.ts", import.meta.url));

if (process.argv[1] === fileURLToPath(import.meta.url)) writeFileSync(TYPES, makeTypes(SCHEMAS));
