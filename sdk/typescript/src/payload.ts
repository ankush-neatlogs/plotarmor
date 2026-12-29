// What of a call is stored: without secrets, and with an honest note of what is missing.
// The rules are those of `plotarmor.runtime.payloads`, so a check finds the same in both records.
import { canonical, sha256 } from "./canonical.ts";
import type { ErrorInfo, Payload } from "./contract.ts";
import { isHidden, isHiddenPair, nameBeside, REDACTED, withoutTokens } from "./secrets.ts";

const MAX_NUMBER = Number.MAX_SAFE_INTEGER;
const MAX_DEPTH = 100;
const MAX_ITEMS = 1_000;
const MAX_INLINE_BYTES = 256 * 1024;
const MAX_ERROR_CHARACTERS = 4_000;
const MAX_PARTS = 1_000_000;
const NOT_BLANK = /[^\s\u001c-\u001f\u0085\ufeff]/u;

export type Fields = Record<string, unknown>;

class TooDeep extends Error {}
class NoJson extends Error {}

/**
 * Copy `value` without the fields in `redact` and without secrets, at any depth, also inside JSON
 * text. What has no exact JSON form, such as a Date or NaN, is taken out by name. An undefined field
 * counts as one that was not given.
 */
export function payload(value: unknown, redact: readonly string[] = []): Payload {
  const parts = new Parts(redact);
  let data: unknown;
  try {
    data = parts.copy(value === undefined ? null : value, "", 0);
  } catch {
    return { state: "not_json", value: null, removed: [], sha256: null };
  }
  const removed = [...parts.redacted, ...parts.lost];
  const text = canonical(data);
  if (Buffer.byteLength(text) > MAX_INLINE_BYTES) {
    return { state: "too_large", value: null, removed, sha256: sha256(text) };
  }
  const state = parts.lost.length ? "partial" : removed.length ? "redacted" : "complete";
  return { state, value: data, removed, sha256: null };
}

/** Whether the whole field is on record. A payload that has no value has no fields either. */
export function has(stored: Payload, name: string): boolean {
  if (stored.state === "too_large" || stored.state === "not_json") return false;
  return !(stored.removed ?? []).some((path) => path.split(".", 1)[0] === name);
}

export function isPlain(value: unknown): value is Fields {
  if (typeof value !== "object" || value === null) return false;
  let parent: object | null;
  try {
    parent = Object.getPrototypeOf(value);
  } catch {
    return false; // a proxy that was revoked
  }
  // An object from another realm, such as a vm, has another Object.prototype, which has no parent.
  return parent === null || (Object.getPrototypeOf(parent) === null && Object.hasOwn(parent, "hasOwnProperty"));
}

/** Whether nothing would get lost in JSON. An undefined field counts as one that was not given. */
export function isJson(value: unknown, depth = 0): boolean {
  if (typeof value === "string") return value.isWellFormed();
  if (typeof value === "number") return Math.abs(value) <= MAX_NUMBER;
  if (value === null || typeof value === "boolean") return true;
  if (depth >= MAX_DEPTH) return false;
  if (Array.isArray(value)) return value.every((item) => isJson(item, depth + 1));
  return isPlain(value) && Object.entries(value).every(
    ([name, item]) => name.isWellFormed() && (item === undefined || isJson(item, depth + 1)),
  );
}

/** The object that a tool returned, also as JSON text. */
export function fieldOf(value: unknown, name: string): unknown {
  const record = typeof value === "string" ? parsed(value) : value;
  return isPlain(record) && Object.hasOwn(record, name) ? record[name] : undefined;
}

class Parts {
  readonly redacted: string[] = [];
  readonly lost: string[] = [];
  readonly #redact: ReadonlySet<string>;
  #count = 0;

  constructor(redact: Iterable<string>) {
    this.#redact = new Set(redact);
  }

  copy(value: unknown, path: string, depth: number): unknown {
    // One object that is in many places is copied to each, which can take for ever.
    if (++this.#count > MAX_PARTS) throw new TooDeep();
    if (value === null || typeof value === "boolean") return value;
    if (typeof value === "string") {
      if (!value.isWellFormed()) throw new NoJson();
      return this.#text(value, path, depth);
    }
    if (typeof value === "number") {
      if (!(Math.abs(value) <= MAX_NUMBER)) throw new NoJson(); // also NaN
      return value === 0 ? 0 : value;
    }
    if (depth >= MAX_DEPTH) throw new TooDeep(); // it may contain itself
    if (Array.isArray(value)) {
      const out: unknown[] = [];
      for (let i = 0; i < Math.min(value.length, MAX_ITEMS); i++) {
        const item: unknown = value[i];
        if (isHiddenPair(item, this.#redact)) {
          this.redacted.push(`${path}${i}.1`);
          out[i] = [this.copy(item[0], "", depth + 1), REDACTED];
          continue;
        }
        this.#part(() => item, String(i), path, depth, (copy) => (out[i] = copy), () => (out[i] = null));
      }
      if (value.length > MAX_ITEMS) this.lost.push(`${path}${MAX_ITEMS}`);
      return out;
    }
    if (!isPlain(value)) throw new NoJson();
    const names = Object.keys(value);
    if (!names.every((name) => name.isWellFormed())) throw new NoJson();
    // Without a prototype, a field that is called __proto__ is a field like any other.
    const out: Fields = Object.create(null);
    const beside = nameBeside(value);
    for (const name of names) {
      this.#part(() => {
        const item = value[name];
        const hide = isHidden(name, item, this.#redact) || (name === "value" && isHidden(beside, item, this.#redact));
        if (!hide || item === undefined || !NOT_BLANK.test(path + name)) return item;
        this.redacted.push(path + name);
        return undefined; // it is left out
      }, name, path, depth, (item) => (out[name] = item));
    }
    return out;
  }

  #part(
    read: () => unknown, name: string, path: string, depth: number, keep: (item: unknown) => void, leave?: () => void,
  ): void {
    const where = path + name;
    const [redacted, lost] = [this.redacted.length, this.lost.length];
    try {
      const item = read();
      if (item === undefined && !leave) return;
      keep(this.copy(item, `${where}.`, depth + 1));
    } catch (error) {
      // Of something without an end nothing is kept, except that it does not cost the other arguments.
      if ((error instanceof TooDeep && (depth > 0 || leave)) || !NOT_BLANK.test(where)) throw error;
      this.redacted.length = redacted; // the whole part is gone, so its own gaps say nothing more
      this.lost.length = lost;
      this.lost.push(where);
      leave?.();
    }
  }

  /** A text that holds JSON with a secret is written anew without it. Any other text stays as it is. */
  #text(value: string, path: string, depth: number): string {
    const [record, isExact] = read(value);
    if (record === undefined) {
      const safe = withoutTokens(value);
      if (safe !== value) this.redacted.push(path.slice(0, -1) || "text");
      return safe;
    }
    const inside = new Parts(this.#redact);
    let cleaned: unknown;
    try {
      cleaned = inside.copy(record, path, depth + 1);
    } catch {
      throw new NoJson(); // nobody looked at all of it, so it may hold a secret
    }
    if (!inside.redacted.length) return value;
    if (inside.lost.length || !isExact) throw new NoJson(); // it cannot be written again as it was
    this.redacted.push(...inside.redacted);
    return JSON.stringify(cleaned);
  }
}

/** The object, list or text in a JSON text, and whether it is exactly what the text says. */
function read(text: string): [unknown, boolean] {
  if (!/^\s*[[{"]/.test(text)) return [undefined, false];
  try {
    return [JSON.parse(text), true];
  } catch {
    // Python writes NaN and Infinity, which are no JSON. The rest of the text may still hold a secret.
    const strict = text.replace(/"(?:[^"\\]|\\[^])*(?:"|$)|-?\bInfinity\b|\bNaN\b/g, (part) => (part[0] === '"' ? part : "null"));
    try {
      return strict === text ? [undefined, false] : [JSON.parse(strict), false];
    } catch {
      return [undefined, false];
    }
  }
}

/** The object, list or text in a JSON text, or undefined. */
export const parsed = (text: string): unknown => read(text)[0];

type Status = "error" | "timeout" | "cancelled";

/**
 * How a call failed. An error text often repeats what was sent. So if the arguments held a secret, or
 * something in `redact`, `hide` is set and the text goes, with every name that the call may have made.
 */
export function errorInfo(
  error: unknown, hide: boolean, known: Readonly<Record<string, unknown>>,
): { status: Status; error: ErrorInfo } {
  const { name, code, text } = describe(error);
  const isKnown = Object.hasOwn(known, code);
  let [status, said]: [Status, string] = ["error", code];
  if (!isKnown && name === "AbortError") status = "cancelled";
  else if (!isKnown && (name === "TimeoutError" || /TIMEDOUT$|_TIMEOUT$/.test(code) || code === "timeout")) {
    [status, said] = ["timeout", "timeout"];
  }
  if (hide) said = isKnown || status === "timeout" ? said : errorName(error);
  let message = hide ? REDACTED : withoutTokens(text.slice(0, MAX_ERROR_CHARACTERS));
  if (!hide && text.length > MAX_ERROR_CHARACTERS) message += `... (${text.length} characters)`;
  return { status, error: { code: withoutTokens(said).toWellFormed(), message: message.toWellFormed() } };
}

/** The name, the code and the text of whatever was thrown. `fetch` puts the real error in `cause`. */
function describe(error: unknown): { name: string; code: string; text: string } {
  try {
    if (typeof error !== "object" || error === null) return { name: "Error", code: "Error", text: String(error) };
    const { name, code, message, cause } = error as { name?: unknown; code?: unknown; message?: unknown; cause?: unknown };
    const own = isText(name) ? name : "Error";
    const inner = typeof cause === "object" && cause !== null ? (cause as { code?: unknown }).code : undefined;
    return { name: own, code: isText(code) ? code : isText(inner) ? inner : own, text: typeof message === "string" ? message : "" };
  } catch {
    return { name: "Error", code: "Error", text: "" };
  }
}

function isText(value: unknown): value is string {
  return typeof value === "string" && NOT_BLANK.test(value);
}

/** The kind of an error, for a place where no data may show up. Anyone can set `error.name` to a text. */
export function errorName(error: unknown): string {
  try {
    const { name } = error as { name?: unknown };
    if (name === "AbortError" || name === "TimeoutError") return name;
    const kind: unknown = Object.getPrototypeOf(error)?.constructor?.name;
    return typeof kind === "string" && /^[\w$]{1,100}$/.test(kind) ? kind : "Error";
  } catch {
    return "Error";
  }
}
