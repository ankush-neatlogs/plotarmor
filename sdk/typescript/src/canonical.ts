// The one text form of a JSON value, as in RFC 8785. `plotarmor.canonical` writes the same bytes.
import { createHash } from "node:crypto";

/** Throws for data without an exact JSON form. A key whose value is undefined is left out. */
export function canonical(value: unknown): string {
  if (typeof value === "string") {
    if (!value.isWellFormed()) throw new TypeError("text is not valid Unicode");
    return JSON.stringify(value);
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new TypeError("NaN and Infinity have no JSON form");
    return JSON.stringify(value);
  }
  if (value === null || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (typeof value !== "object") throw new TypeError(`${typeof value} has no JSON form`);
  const entries = value as Record<string, unknown>;
  const names = Object.keys(entries).filter((name) => entries[name] !== undefined).sort();
  return `{${names.map((name) => `${canonical(name)}:${canonical(entries[name])}`).join(",")}}`;
}

export function sha256(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}
