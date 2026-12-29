// Which names hold a secret, and which text does. The rules are those of `plotarmor.runtime.payloads`.
export const REDACTED = "[redacted]";

const MAX_OBJECTS = 10_000;

const list = (text: string): readonly string[] => text.split(" ");
const words = (text: string): ReadonlySet<string> => new Set(list(text));

const WORD = /[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+/g;
const SECRETS = words("password passwords passwd pwd passphrase secret secrets credential credentials bearer jwt");
const KEYS = words("access api encryption private secret signing"); // an api key, and no other key
// Such tokens are counted: they are words of a model, and no secrets.
const COUNTS = list(
  "accepted audio average avg billable billed budget cache cached completion context count estimated extra generated " +
    "image input left limit max maximum min minimum model num number output per prediction prompt reasoning rejected " +
    "remaining response spent text thinking tool total unused used",
);
// Such a token is a place in a list. It is evidence, and it opens nothing.
const PLACES = list("continuation cursor next page pagination prev previous sync");
const HEADERS = words(
  "access api auth bearer client header headers http id private proxy refresh request response secret session set x",
);
const FORMS = words("b64 base64 confirm confirmation encoded hash header pem plain raw string text value");
// One word that holds several, such as `apikey` or `dbpassword`.
const JOINED = new RegExp(
  "^(?:.*(password|passwd|pwd|passphrase|(api|access|secret|private)key)" +
    "|x?(api|access|private|secret|client|auth|session|refresh|id|bearer)?(secret|credentials?|authorization|(set)?cookie))$",
);

/**
 * Whether `value`, or whatever is under this name, is a secret. The last words of a name say what the
 * value is, so `db_password`, `openaiApiKey` and `Proxy-Authorization` are secrets. `password_policy_url`
 * is a link, `token_count` a number and `next_page_token` a place in a list: they stay in the record.
 */
export function isSecret(name: string, value?: unknown): boolean {
  const found = (name.match(WORD) ?? []).map((word) => word.toLowerCase());
  while (found.length > 1 && (FORMS.has(found.at(-1)!) || /^[0-9]+$/.test(found.at(-1)!))) found.pop();
  const [last, before = ""] = [found.at(-1), found.at(-2)];
  if (last === undefined || found[0] === "is" || found[0] === "has") return false;
  if (last === "key" || last === "keys") return KEYS.has(before);
  for (const [ending, harmless] of [["tokens", COUNTS], ["token", PLACES]] as const) {
    if (!last.endsWith(ending)) continue;
    const joined = last.slice(0, -ending.length); // as in `nextpagetoken`
    const isHarmless = joined ? harmless.some((word) => joined.endsWith(word)) : harmless.includes(before);
    return !isHarmless && !isCount(value);
  }
  // `payment_authorization` is a business record.
  if (["authorization", "cookie", "cookies"].includes(last)) return found.slice(0, -1).every((word) => HEADERS.has(word));
  return SECRETS.has(last) || JOINED.test(last);
}

/** A number, or some of them, as in `{ tokens: { input: 900, output: 60 } }`. No token is a number. */
function isCount(value: unknown): boolean {
  const items = typeof value === "object" && value !== null ? Object.values(value) : [value];
  return items.length > 0 && items.every((item) => typeof item === "number" || typeof item === "boolean");
}

export function isHidden(name: unknown, value: unknown, redact: ReadonlySet<string>): boolean {
  return typeof name === "string" && (redact.has(name) || isSecret(name, value));
}

/** What the `value` of a record is called, as in a list of headers: `{ name: "Cookie", value: ... }`. */
export function nameBeside(record: Readonly<Record<string, unknown>>): unknown {
  return Object.hasOwn(record, "value") ? [record.name, record.key, record.header].find((name) => typeof name === "string") : undefined;
}

/** A name with its secret, as headers are often listed: `["Authorization", ...]`. */
export function isHiddenPair(item: unknown, redact: ReadonlySet<string>): item is [string, unknown] {
  return Array.isArray(item) && item.length === 2 && isHidden(item[0], item[1], redact);
}

const VALUE = String.raw`[\p{L}\p{N}_.~+/=\-]`;
// After a known scheme one value is taken, and otherwise the rest of the line or of the quoted text.
const HEADER = new RegExp(
  String.raw`(\bauthorization["']?\s*[:=]\s*["']?)((?:bearer|basic|token)(?:\s|%20)+${VALUE}+|[^"'\r\n]+)`, "giu",
);
const COOKIE = /(\bcookie["']?\s*:\s*["']?)([^\s=;"']+=[^"'\r\n]+)/giu;
// "The bearer of this letter" is no secret: a token has a digit, or it is long.
const BEARER = new RegExp(String.raw`(\bbearer(?:[\s:=]|%20)+)((?=${VALUE}*\p{Nd})${VALUE}{4,}|${VALUE}{20,})`, "giu");
// A password in an address, or a token in place of the user. Each search starts at `://` and ends at a slash.
const ADDRESS = /(:\/\/[^\s/:@"'<>]*:)[^\s/"'<>]+(?=@)|(:\/\/)[^\s/:@"'<>]{20,}(?=@)/gu;
const PRIVATE_KEY = new RegExp(
  "-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----[^]*?" +
    "(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|$)", // one that was cut has no end
  "g",
);

/**
 * The text without the secrets that can be told from the words around them: private keys, passwords in an
 * address, Authorization and Cookie headers, and bearer tokens.
 */
export function withoutTokens(text: string): string {
  let safe = text.replace(PRIVATE_KEY, REDACTED)
    .replace(ADDRESS, (_, user?: string, start?: string) => `${user ?? start}${REDACTED}`);
  for (const pattern of [HEADER, COOKIE, BEARER]) safe = safe.replace(pattern, `$1${REDACTED}`);
  return safe;
}

const isObject = (value: unknown): value is object => (typeof value === "object" && value !== null) || typeof value === "function";

/** Also those that a loop over the object does not show. */
const ownFields = (value: object): [string, unknown][] =>
  Object.getOwnPropertyNames(value).map((name) => [name, (value as Record<string, unknown>)[name]]);

/**
 * Whether the arguments of a call hold a value under a secret name or one in `redact`. Asked before the
 * call: a tool may take such a field out of its arguments, and then put its value in an error text.
 */
export function holdsSecret(value: unknown, redact: readonly string[], parsed: (text: string) => unknown): boolean {
  const hidden = new Set(redact);
  const seen = new Set<object>();
  // Nothing, or true and false, say nothing in a text.
  const named = (name: unknown, item: unknown) => item != null && typeof item !== "boolean" && isHidden(name, item, hidden);
  const waiting: unknown[] = [value];
  try {
    while (waiting.length) {
      let next = waiting.pop();
      if (typeof next === "string") next = parsed(next);
      // A function can carry fields of its own, such as a client with its password.
      if (!isObject(next) || seen.has(next) || ArrayBuffer.isView(next)) continue;
      if (seen.size > MAX_OBJECTS || (Array.isArray(next) && next.length > MAX_OBJECTS)) return true; // too much to look at
      seen.add(next);
      const entries: Iterable<[unknown, unknown]> = next instanceof Map || next instanceof Headers
        ? next.entries() as Iterable<[unknown, unknown]>
        : next instanceof Set ? [...next].map((item) => [null, item]) : ownFields(next);
      const beside = nameBeside(next as Record<string, unknown>);
      for (const [name, item] of entries) {
        if (named(name, item) || (name === "value" && named(beside, item))) return true;
        if (Array.isArray(item) && item.length === 2 && named(item[0], item[1])) return true;
        waiting.push(item);
      }
      // An object of a class may show its secret only through a getter.
      let kind: object | null = Array.isArray(next) ? null : Object.getPrototypeOf(next);
      for (; kind && Object.getPrototypeOf(kind); kind = Object.getPrototypeOf(kind)) {
        if (Object.getOwnPropertyNames(kind).some((name) => isHidden(name, "", hidden))) return true;
      }
    }
  } catch {
    return true;
  }
  return false;
}
