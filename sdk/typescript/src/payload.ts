// What of a call is stored: without secrets, and with an honest note of what is missing.
// The rules are those of `plotarmor.runtime.payloads`, so a check finds the same in both records.
import { canonical, sha256 } from "./canonical.ts";
import type { ErrorInfo, Payload } from "./contract.ts";

const MAX_NUMBER = Number.MAX_SAFE_INTEGER;
const MAX_DEPTH = 100;
const MAX_ITEMS = 1_000;
const MAX_INLINE_BYTES = 256 * 1024;
const MAX_ERROR_CHARACTERS = 4_000;
const REDACTED = "[redacted]";
const NOT_BLANK = /[^\s\u001c-\u001f\u0085\ufeff]/u;
const SECRET = new RegExp(
  "^(x?(api|access|private|secret|client|auth|session|refresh|id|bearer)?" +
    "(password|passwd|passphrase|secret|secretkey|token|apikey|accesskey|privatekey|authorization" +
    "|credentials?|cookie|setcookie))$",
);

export type Fields = Record<string, unknown>;

class TooDeep extends Error {}
class NoJson extends Error {}

/** `Api-Key`, `api_key` and `apiKey` are one name. `next_page_token` is not a secret. */
export function isSecret(name: string): boolean {
  return SECRET.test(name.replace(/[-_ ]/g, "").toLowerCase());
}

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
  const parent: object | null = Object.getPrototypeOf(value);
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

  constructor(redact: Iterable<string>) {
    this.#redact = new Set(redact);
  }

  copy(value: unknown, path: string, depth: number): unknown {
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
        this.#part(() => value[i], String(i), path, depth, (item) => (out[i] = item), () => (out[i] = null));
      }
      if (value.length > MAX_ITEMS) this.lost.push(`${path}${MAX_ITEMS}`);
      return out;
    }
    if (!isPlain(value)) throw new NoJson();
    const names = Object.keys(value);
    if (!names.every((name) => name.isWellFormed())) throw new NoJson();
    // Without a prototype, a field that is called __proto__ is a field like any other.
    const out: Fields = Object.create(null);
    for (const name of names) {
      if ((this.#redact.has(name) || isSecret(name)) && NOT_BLANK.test(path + name)) {
        this.redacted.push(path + name);
      } else {
        this.#part(() => value[name], name, path, depth, (item) => (out[name] = item));
      }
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
    const record = parsed(value);
    if (record === undefined || typeof record === "number") return value;
    const inside = new Parts(this.#redact);
    let cleaned: unknown;
    try {
      cleaned = inside.copy(record, path, depth + 1);
    } catch {
      throw new NoJson(); // nobody looked at all of it, so it may hold a secret
    }
    if (!inside.redacted.length) return value;
    if (inside.lost.length) throw new NoJson(); // it cannot be written again as it was
    this.redacted.push(...inside.redacted);
    return JSON.stringify(cleaned);
  }
}

function parsed(text: string): unknown {
  if (!/^\s*[[{"]/.test(text)) return undefined;
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

/** Whether something in the arguments of a call must not show up in the text of an error. */
function hides(args: readonly unknown[], redact: readonly string[]): boolean {
  const all = args.map((value) => {
    const parts = new Parts(redact);
    try {
      parts.copy(value, "", 0);
    } catch {
      return { redacted: 0, lost: 1 };
    }
    return { redacted: parts.redacted.length, lost: parts.lost.length };
  });
  // Later arguments, such as the options of a framework, often have no JSON form and are not recorded.
  return all.some(({ redacted }) => redacted > 0) || (all[0]?.lost ?? 0) > 0;
}

/** How a call failed. An error text often repeats what was sent, so with a redacted argument it goes. */
export function errorInfo(
  error: unknown, args: readonly unknown[], redact: readonly string[], known: Readonly<Record<string, unknown>>,
): { status: "error" | "timeout" | "cancelled"; error: ErrorInfo } {
  const [name, code, text] = describe(error);
  let status: "error" | "timeout" | "cancelled" = "error";
  let said = code;
  if (!Object.hasOwn(known, code)) {
    if (name === "AbortError") status = "cancelled";
    else if (name === "TimeoutError" || /TIMEDOUT$|_TIMEOUT$/.test(code) || code === "timeout") {
      [status, said] = ["timeout", "timeout"];
    }
  }
  const hide = hides(args, redact);
  if (hide && said !== name && said !== "timeout" && !Object.hasOwn(known, said)) said = name;
  let message = hide ? REDACTED : text.slice(0, MAX_ERROR_CHARACTERS).toWellFormed();
  if (!hide && text.length > MAX_ERROR_CHARACTERS) message += `... (${text.length} characters)`;
  return { status, error: { code: said.toWellFormed(), message } };
}

/** The name, the code and the text of whatever was thrown. `fetch` puts the real error in `cause`. */
function describe(error: unknown): [string, string, string] {
  try {
    if (typeof error !== "object" || error === null) return ["Error", "Error", String(error)];
    const { name, code, message, cause } = error as { name?: unknown; code?: unknown; message?: unknown; cause?: unknown };
    const own = isText(name) ? name : "Error";
    const inner = typeof cause === "object" && cause !== null ? (cause as { code?: unknown }).code : undefined;
    return [own, isText(code) ? code : isText(inner) ? inner : own, typeof message === "string" ? message : ""];
  } catch {
    return ["Error", "Error", ""];
  }
}

function isText(value: unknown): value is string {
  return typeof value === "string" && NOT_BLANK.test(value);
}

export function errorName(error: unknown): string {
  return describe(error)[0].toWellFormed();
}
