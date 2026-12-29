// The records and their text form are those of the contract in schemas/ and of Python.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { CONTRACT, FOLDER, makeContract } from "../scripts/make-contract.ts";
import { canonical, sha256 } from "../src/canonical.ts";
import { check } from "../src/check.ts";
import { Armor } from "../src/index.ts";
import { errorInfo, parsed, payload } from "../src/payload.ts";
import { microusd } from "../src/run.ts";
import { holdsSecret, isSecret, withoutTokens } from "../src/secrets.ts";
import { describe, TOOL_CHECKS, type ToolSettings } from "../src/tool.ts";
import { TOOLS } from "./desk.ts";
import { ask } from "./python.ts";

const vectors = (name: string) => JSON.parse(readFileSync(new URL(`../../../tests/contracts/${name}.json`, import.meta.url), "utf8"));
const RECORDS: Record<string, string> = { event: "Event", "tool-definition": "ToolDef", "run-context": "RunContext" };
const all = (name: string): unknown[] => [vectors(`valid/${name}`)].flat();

type Values = {
  payloads: unknown[]; secret: boolean[]; by_words: boolean; microusd: number[]; tool_checks: string[]; hashes: string[];
};

test("src/contract.ts is up to date with schemas/", () => {
  assert.equal(readFileSync(CONTRACT, "utf8"), makeContract(FOLDER), "run `npm run contract`");
});

test("the text form is that of the shared vectors", () => {
  const { valid, numbers } = vectors("canonical");
  assert.ok(valid.length > 3 && numbers.length > 20);
  for (const { json, canonical: text, sha256: hash } of valid) {
    assert.equal(canonical(JSON.parse(json)), text);
    assert.equal(sha256(text), hash);
  }
  for (const { ieee754, canonical: text } of numbers) {
    assert.equal(canonical(Buffer.from(ieee754, "hex").readDoubleBE()), text);
  }
  for (const value of [NaN, Infinity, "\ud800", { "\ud800": 1 }, () => {}, 1n]) assert.throws(() => canonical(value));
});

test("a record that the schema refuses is refused here", () => {
  let seen = 0;
  for (const [name, type] of Object.entries(RECORDS)) for (const record of all(name)) check(type, record);
  for (const { record, item, set, why, caught_by } of vectors("invalid")) {
    if (caught_by !== "schema" || !(record in RECORDS)) continue;
    const changed = structuredClone(all(record)[item]) as Record<string, unknown>;
    for (const [path, value] of Object.entries(set)) {
      const steps = path.split(".");
      const last = steps.pop()!;
      const at = steps.reduce((node, step) => node[step] as Record<string, unknown>, changed);
      at[last] = value;
    }
    assert.throws(() => check(RECORDS[record]!, changed), why);
    seen++;
  }
  assert.ok(seen >= 5, String(seen));
});

test("a payload is what Python stores for the same value", () => {
  const deep = (levels: number): unknown => (levels ? [deep(levels - 1)] : 1);
  const cases: [unknown, string[]][] = [
    [null, []], [{ a: 1, b: [1.5, "é", true] }, []], [-0, []],
    [{ password: "x", card: { number: 4, "Api-Key": "k" }, next_page_token: "n" }, ["number"]],
    [[{ note: "x" }, { note: "y", b: 1 }], ["note"]],
    [{ body: '{"token": "x", "a": 1}', plain: '{"a":   1}', text: "{not json" }, []],
    [{ big: 2 ** 53, ok: 2 ** 53 - 1, float: 1e300 }, []],
    [{ rows: Array.from({ length: 1_002 }, (_, i) => i) }, []],
    [{ text: "x".repeat(300_000) }, []],
    [{ deep: deep(120), a: 1 }, []], [deep(120), []], [deep(99), []],
    [JSON.parse('{"__proto__": {"a": 1}, "constructor": 2}'), []],
    [{ "": 1, " ": { password: 1 } }, []],
    [{ list: [2 ** 60, 1] }, []],
  ];
  const { payloads } = ask<Values>("values.py", [], { payloads: cases });
  for (const [i, [value, redact]] of cases.entries()) {
    const ours = JSON.parse(canonical(payload(value, redact)));
    const theirs = payloads[i] as { value: { body?: string } };
    // The JSON text that is written anew has other spaces in Python.
    if (typeof theirs.value?.body === "string") theirs.value.body = JSON.stringify(JSON.parse(theirs.value.body));
    assert.deepEqual(ours, JSON.parse(JSON.stringify(theirs)), `case ${i}`);
  }
});

test("a value without a JSON form is taken out by name, and the rest is kept", () => {
  const circle: Record<string, unknown> = { a: 1 };
  circle.self = circle;
  const cases: [unknown, unknown][] = [
    [{ at: new Date(0), a: 1, gone: undefined }, { state: "partial", value: { a: 1 }, removed: ["at"], sha256: null }],
    [{ list: [1, () => {}] }, { state: "partial", value: { list: [1, null] }, removed: ["list.1"], sha256: null }],
    [circle, { state: "partial", value: { a: 1 }, removed: ["self"], sha256: null }],
    [new Map(), { state: "not_json", value: null, removed: [], sha256: null }],
    [undefined, { state: "complete", value: null, removed: [], sha256: null }],
    // JavaScript cannot read this id exactly, so writing the text again would make up another one.
    [{ body: '{"token": "x", "id": 12345678901234567890}' }, { state: "partial", value: {}, removed: ["body"], sha256: null }],
    // Python writes NaN and Infinity. With them it is no JSON, and it may hold a secret all the same.
    [{ body: '{"password": "x", "score": NaN}' }, { state: "partial", value: {}, removed: ["body"], sha256: null }],
    [{ body: '[{"token": "\\"NaN"}, -Infinity]' }, { state: "partial", value: {}, removed: ["body"], sha256: null }],
    [{ body: '{"score": NaN}' }, { state: "complete", value: { body: '{"score": NaN}' }, removed: [], sha256: null }],
  ];
  for (const [value, expected] of cases) assert.deepEqual(JSON.parse(canonical(payload(value))), expected);
});

const HIDDEN = [
  "db_password", "stripe_api_key", "prod_db_pwd", "openai_api_key", "aws_secret_access_key", "github_token", "pwd", "openaiApiKey",
  "OAuthToken", "GITHUB-TOKEN", "Proxy-Authorization", "http.request.header.authorization", "client_secret_value", "password2",
  "dbpassword", "password", "token", "authorization", "x-api-key", "apikey", "client_secret", "clientsecret", "refreshToken",
  "Set-Cookie", "credentials", "private_key", "bearer_token", "id_token", "session_cookie", "user_token", "csrfToken",
  "password_hash", "passwordConfirm", "jwt", "signing_key", "access_tokens", "github_tokens", "userTokens", "tokens", "slacktoken",
];
const KEPT = [
  "token_count", "max_tokens", "input_tokens", "secretary", "password_policy_url", "next_page_token", "nextPageToken",
  "nextpagetoken", "sync_token", "key", "order_key", "idempotency_key", "aws_access_key_id", "payment_authorization", "has_password",
  "token_type", "author", "monkey", "cache_read_input_tokens", "maxtokens", "tokens_used", "keys", "", "order_id", "é",
];
const SECRET = "synthetic-value-7391"; // made up here, and valid nowhere
const KEY = "PRIVATE KEY-----"; // apart, because scripts/secret_scan.py looks for the whole line. There is no key here
// Python follows these rules from SEC-015 and SEC-018 on. Until they are on main, only what is written here is compared.
const RULES: [unknown, { state: string; value: unknown; removed: string[] }][] = [
  [
    { headers: [{ name: "Cookie", value: SECRET }, { name: "Accept", value: "json" }], pairs: [["X-Api-Key", SECRET], ["Accept", "json"]] },
    {
      state: "redacted", removed: ["headers.0.value", "pairs.0.1"],
      value: { headers: [{ name: "Cookie" }, { name: "Accept", value: "json" }], pairs: [["X-Api-Key", "[redacted]"], ["Accept", "json"]] },
    },
  ],
  [
    { usage: { tokens: { input: 900 } }, tokens: 5, password: 123456 },
    { state: "redacted", removed: ["password"], value: { usage: { tokens: { input: 900 } }, tokens: 5 } },
  ],
  [{ db_password: SECRET, a: 1 }, { state: "redacted", removed: ["db_password"], value: { a: 1 } }],
  [`{"login": {"github_token": "${SECRET}"}}`, { state: "redacted", removed: ["login.github_token"], value: '{"login": {}}' }],
];

test("a secret is known by the last words of its name", () => {
  assert.deepEqual(HIDDEN.filter((name) => !isSecret(name)), []);
  assert.deepEqual(KEPT.filter((name) => isSecret(name)), []);
  // Python follows this rule from SEC-018 on. Until that is on main, its old rule cannot be compared.
  const names = [...HIDDEN, ...KEPT];
  const { secret, by_words } = ask<Values>("values.py", [], { names });
  if (by_words) assert.deepEqual(names.map((name) => isSecret(name)), secret);
});

test("a number is no token, but it can be a password", () => {
  for (const value of [900, 0.5, [101, 7592], { input: 900, output: 60 }]) {
    for (const name of ["tokens", "spent_by_ana_tokens"]) assert.ok(!isSecret(name, value), JSON.stringify(value));
  }
  for (const value of ["900", ["900"], [], { github: "x" }, { input: 900, github: "x" }, null, undefined]) {
    assert.ok(isSecret("tokens", value), JSON.stringify(value));
  }
  assert.ok(isSecret("password", 123456));
});

test("secrets in pairs, in counts and under long names are taken out as in Python", () => {
  const { payloads, by_words } = ask<Values>("values.py", [], { payloads: RULES.map(([value]) => [value, []]) });
  for (const [i, [value, expected]] of RULES.entries()) {
    const ours = JSON.parse(canonical(payload(value)));
    if (typeof ours.value === "string") [ours.value, expected.value] = [ours.value, expected.value].map((text) => JSON.parse(text as string));
    assert.deepEqual(ours, { ...expected, sha256: null }, `case ${i}`);
    const theirs = payloads[i] as { value: unknown };
    if (typeof theirs.value === "string") theirs.value = JSON.parse(theirs.value);
    if (by_words) assert.deepEqual(ours, theirs, `case ${i}`);
  }
  for (const [value] of RULES.slice(0, 1)) {
    assert.ok(holdsSecret([value], [], parsed) && holdsSecret([{ pairs: [["X-Api-Key", SECRET]] }], [], parsed));
  }
  assert.ok(!holdsSecret([{ usage: { tokens: { input: 900 } }, page: ["order", "order-1"] }], [], parsed));
});

test("a token in a text is taken out, and the text says so", () => {
  const texts = [
    `refused: Bearer ${SECRET}, try later`, `refused: Authorization: Bearer ${SECRET}`, `refused: authorization=Basic ${SECRET}`,
    `refused: {'Authorization': '${SECRET}', 'Accept': 'json'}`, `refused: GET /orders?auth=bearer%20${SECRET}`,
    `refused: postgresql://admin:${SECRET}@db.example/orders?ssl=1`, `refused: https://${SECRET}@git.example/repo.git`,
    `refused: 'Cookie: theme=dark; session=${SECRET}'`,
    `refused: -----BEGIN RSA ${KEY}\n${SECRET}\n-----END RSA ${KEY} in the file`,
    `refused: -----BEGIN ${KEY}\\n${SECRET}`,
  ];
  const { payloads, by_words } = ask<Values>("values.py", [], { payloads: texts.map((text) => [text, []]) });
  for (const [i, text] of texts.entries()) {
    if (by_words) assert.deepEqual(JSON.parse(canonical(payload(text))), payloads[i], text);
    assert.ok(!withoutTokens(text).includes(SECRET) && withoutTokens(text).startsWith("refused: "), text);
    assert.partialDeepStrictEqual(payload({ note: text }), { state: "redacted", removed: ["note"] });
    assert.partialDeepStrictEqual(payload(text), { state: "redacted", removed: ["text"] });
    assert.ok(!errorInfo(new Error(text), false, {}).error.message.includes(SECRET));
  }
  for (const whole of [
    "The bearer of this voucher gets one refund. Bearer instruments are not accepted.",
    "See https://shop.example:8080/orders/1?by=ana@shop.example or http://ana@shop.example, or write to ana@shop.example",
    "One cookie: chocolate. Your public key is -----BEGIN PUBLIC KEY-----",
  ]) {
    assert.deepEqual([payload(whole).value, payload(whole).state], [whole, "complete"]);
  }
  // No clock: a pattern that tried every start against every end would never finish these.
  for (const part of [
    "bearer ", "authorization ", "authorization:", "cookie:a", "a", "a.", "://", "://a:", "://a:b", "-----BEGIN ",
    `-----BEGIN ${KEY}`, "-----BEGIN PRIVATE KEY", "A PRIVATE KEY", '{"\\"', '["NaN', "-Infinity ",
  ]) {
    withoutTokens(part.repeat(1_000_000 / part.length));
    parsed(`[${part.repeat(1_000_000 / part.length)}`);
  }
});

test("costs and tool checks are those of Python", () => {
  const dollars = [0, 0.002, 0.0011, 0.1 + 0.2, 1.1, 0.0000001, 12.345678, 4.35, 1e-9, 1234.567891];
  const found = ask<Values>("values.py", [], { dollars });
  assert.deepEqual(TOOL_CHECKS, found.tool_checks);
  assert.deepEqual(dollars.map(microusd), found.microusd);
});

test("an error keeps its code, and hides what was redacted", () => {
  const known = { declined: "no_effect" };
  const make = (more: object) => Object.assign(new Error("card 4242 of ana was refused"), more);
  const of = (more: object, args: object = {}) => {
    const { status, error } = errorInfo(make(more), holdsSecret([args], ["card"], parsed), known);
    return [status, error.code, error.message];
  };
  const text = "card 4242 of ana was refused";
  assert.deepEqual(of({}), ["error", "Error", text]);
  assert.deepEqual(of({ code: "declined" }), ["error", "declined", text]);
  assert.deepEqual(of({ name: "TimeoutError" }), ["timeout", "timeout", text]);
  assert.deepEqual(of({ cause: { code: "UND_ERR_HEADERS_TIMEOUT" } }), ["timeout", "timeout", text]);
  assert.deepEqual(of({ code: "ETIMEDOUT" }), ["timeout", "timeout", text]);
  assert.deepEqual(of({ name: "AbortError" }), ["cancelled", "AbortError", text]);
  assert.deepEqual(of({ code: "declined" }, { card: "4242" }), ["error", "declined", "[redacted]"]);
  assert.deepEqual(of({ code: "4242" }, { card: "4242" }), ["error", "Error", "[redacted]"]);
  assert.deepEqual(of({ code: "4242" }, { more: { password: "4242" } }), ["error", "Error", "[redacted]"]);
  assert.deepEqual(of({ name: "card 4242" }, { card: "4242" }), ["error", "Error", "[redacted]"]);
  assert.deepEqual(of({ name: "TimeoutError" }, { card: "4242" }), ["timeout", "timeout", "[redacted]"]);
});

test("settings that contradict each other are refused while the program starts", () => {
  const good = TOOLS.create_refund;
  const wrong: [Record<string, unknown>, RegExp][] = [
    [{ side_effect: "read" }, /a read has no action/], [{ side_effect: "maybe" }, /side_effect/],
    [{ timeout_ms: null }, /needs timeout_ms/], [{ timeout_ms: 0 }, /timeout_ms/], [{ identity_fields: "orderId" }, /"orderId" is not/],
    [{ identity_fields: [] }, /content_fields needs/], [{ content_fields: "order_id" }, /once/], [{ content_fields: "key" }, /makes it up/],
    [{ key_argument: null }, /goes together/], [{ input_schema: { type: "string" } }, /"object"/],
    [{ input_schema: { type: "object", parse: () => 1 } }, /library|JSON/], [{ not_applicable: { speed: "no" } }, /"speed"/],
    [{ not_applicable: { idempotency: "no" } }, /always applies/], [{ settle_ms: 5 }, /needs read_back/],
    [{ effect_id_field: null, read_back: () => [] }, /needs effect_id_field/], [{ unknown: 1 }, /no field "unknown"/],
    [{ name: "a b" }, /name/],
  ];
  assert.ok(describe(good, "f"));
  for (const [change, message] of wrong) {
    assert.throws(() => describe({ ...good, ...change } as ToolSettings, "f"), message, JSON.stringify(change));
  }
  for (const { record, item, set, why } of vectors("invalid")) {
    if (record !== "tool-definition") continue;
    const { read_back, ...valid } = all(record)[item] as Record<string, unknown>;
    assert.throws(() => describe({ ...valid, ...(read_back ? { read_back: () => [] } : {}), ...set } as never, "f"), why);
  }
  const armor = new Armor({ agent: { name: "a", version: "1" }, events: { append() {} } });
  const wrapped = armor.tool(good, () => 1);
  assert.throws(() => armor.tool(good, wrapped), /wrapped already/);
  assert.throws(() => armor.tool({ ...good, version: "2" }, () => 1), /two different tools/);
});
