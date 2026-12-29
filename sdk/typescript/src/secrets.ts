// Which names hold a secret, and which text does. The rules are those of `plotarmor.runtime.payloads`.
export const REDACTED = "[redacted]";

const MAX_OBJECTS = 10_000;

const words = (text: string): ReadonlySet<string> => new Set(text.split(" "));

const WORD = /[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+/g;
const SECRETS = words("password passwords passwd pwd passphrase secret secrets credential credentials bearer jwt");
const KEYS = words("access api encryption private secret signing"); // an api key, and no other key
const TOKENS = words("access api auth bearer refresh session"); // access tokens, but not max tokens
// Such a token is a place in a list. It is evidence, and it opens nothing.
const PLACES = words("continuation cursor next page pagination prev previous sync");
const HEADERS = words(
  "access api auth bearer client header headers http id private proxy refresh request response secret session set x",
);
const FORMS = words("b64 base64 confirm confirmation encoded hash header pem plain raw string text value");
// One word that holds several, such as `apikey` or `dbpassword`.
const JOINED = new RegExp(
  "^(?:.*(password|passwd|pwd|passphrase|(api|access|secret|private)key)" +
    "|(?!.*(page|cursor|continuation|sync)token).*token" +
    "|x?(api|access|private|secret|client|auth|session|refresh|id|bearer)?(secret|credentials?|authorization|(set)?cookie))$",
);

/**
 * The last words of a name say what the value is, so `db_password`, `openaiApiKey` and
 * `Proxy-Authorization` are secrets. `password_policy_url` is a link, `token_count` a number and
 * `next_page_token` a place in a list: they stay in the record.
 */
export function isSecret(name: string): boolean {
  const found = (name.match(WORD) ?? []).map((word) => word.toLowerCase());
  while (found.length > 1 && (FORMS.has(found.at(-1)!) || /^[0-9]+$/.test(found.at(-1)!))) found.pop();
  const [last, before = ""] = [found.at(-1), found.at(-2)];
  if (last === undefined || found[0] === "is" || found[0] === "has") return false;
  if (last === "key" || last === "keys") return KEYS.has(before);
  if (last === "token") return !PLACES.has(before);
  if (last === "tokens") return TOKENS.has(before);
  // `payment_authorization` is a business record.
  if (["authorization", "cookie", "cookies"].includes(last)) return found.slice(0, -1).every((word) => HEADERS.has(word));
  return SECRETS.has(last) || JOINED.test(last);
}

const VALUE = String.raw`[\p{L}\p{N}_.~+/=\-]`;
// After a known scheme one value is taken, and otherwise the rest of the line or of the quoted text.
const HEADER = new RegExp(
  String.raw`(\bauthorization["']?\s*[:=]\s*["']?)((?:bearer|basic|token)(?:\s|%20)+${VALUE}+|[^"'\r\n]+)`, "giu",
);
// "The bearer of this letter" is no secret: a token has a digit, or it is long.
const BEARER = new RegExp(String.raw`(\bbearer(?:[\s:=]|%20)+)((?=${VALUE}*\p{Nd})${VALUE}{4,}|${VALUE}{20,})`, "giu");

/** The text without the value of an Authorization header, and without bearer tokens. */
export function withoutTokens(text: string): string {
  return text.replace(HEADER, `$1${REDACTED}`).replace(BEARER, `$1${REDACTED}`);
}

/**
 * Whether the arguments of a call hold a value under a secret name or one in `redact`. Asked before the
 * call: a tool may take such a field out of its arguments, and then put its value in an error text.
 */
export function holdsSecret(value: unknown, redact: readonly string[], parsed: (text: string) => unknown): boolean {
  const hidden = new Set(redact);
  const seen = new Set<object>();
  const named = (name: unknown, item: unknown) =>
    typeof name === "string" && item !== null && item !== undefined && typeof item !== "boolean"
      && (hidden.has(name) || isSecret(name));
  const waiting: unknown[] = [value];
  try {
    while (waiting.length) {
      let next = waiting.pop();
      if (typeof next === "string") next = parsed(next);
      if (typeof next !== "object" || next === null || seen.has(next) || ArrayBuffer.isView(next)) continue;
      if (seen.size > MAX_OBJECTS || (Array.isArray(next) && next.length > MAX_OBJECTS)) return true; // too much to look at
      seen.add(next);
      const entries: Iterable<[unknown, unknown]> = next instanceof Map || next instanceof Headers
        ? next.entries() as Iterable<[unknown, unknown]>
        : next instanceof Set ? [...next].map((item) => [null, item]) : Object.entries(next);
      for (const [name, item] of entries) {
        if (named(name, item)) return true;
        waiting.push(item);
      }
      // An object of a class may show its secret only through a getter.
      let kind: object | null = Array.isArray(next) ? null : Object.getPrototypeOf(next);
      for (; kind && Object.getPrototypeOf(kind); kind = Object.getPrototypeOf(kind)) {
        if (Object.getOwnPropertyNames(kind).some((name) => hidden.has(name) || isSecret(name))) return true;
      }
    }
  } catch {
    return true;
  }
  return false;
}
