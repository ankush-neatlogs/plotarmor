// The API of docs/architecture.md, section 10, answered from examples.json. For development and tests
// only: nothing in src/ imports it, and tests/unit/build.test.ts checks that no build contains it.
import { readFileSync } from "node:fs";
import type {
  ActionReceipt, Assessment, ClaimReceipt, Certificate, DriftReport, Event, Passport, Revocation, RunResult,
  UnverifiedCertificate, Verification,
} from "../src/api/types.ts";

export type Examples = {
  note: string;
  now_ms: number;
  assessments: Assessment[];
  certificates: UnverifiedCertificate[];
  revocations: Revocation[];
  drift_reports: DriftReport[];
  action_receipts: ActionReceipt[];
  claim_receipts: ClaimReceipt[];
  passports: Passport[];
  results: Record<string, RunResult>;
  events: Record<string, Event[]>;
};

export const examples: Examples = JSON.parse(readFileSync(new URL("./examples.json", import.meta.url), "utf8"));

type Reply = { status: number; body: unknown };
const ok = (body: unknown): Reply => ({ status: 200, body });
const no = (status: number, message: string): Reply => ({ status, body: { error: { message } } });
const orMissing = (record: unknown) => (record === undefined ? no(404, "There is no such record in this project.") : ok(record));

/** A page of at most 200, like the service. `cursor` is opaque to a client. */
function page(records: readonly unknown[], params: URLSearchParams): Reply {
  const limit = Math.min(Number(params.get("limit") ?? 50), 200);
  const cursor = params.get("cursor");
  const start = cursor === null ? 0 : Number(/^after-(\d+)$/.exec(Buffer.from(cursor, "base64url").toString())?.[1]);
  if (!Number.isInteger(start) || !(limit > 0)) return no(400, "This cursor is not valid. Start again from the first page.");
  const end = start + limit;
  const next_cursor = end < records.length ? Buffer.from(`after-${end}`).toString("base64url") : null;
  return ok({ records: records.slice(start, end), next_cursor });
}

const certificateOf = (signed: UnverifiedCertificate): Certificate => JSON.parse(signed.payload);

function matching<T>(records: readonly T[], params: URLSearchParams): T[] {
  const wanted = [...params].filter(([name]) => name !== "cursor" && name !== "limit");
  const at = (record: unknown, path: string) =>
    path.split(".").reduce<unknown>((node, part) => (node as Record<string, unknown> | undefined)?.[part], record);
  return records.filter((record) => wanted.every(([path, value]) => String(at(record, path)) === value));
}

export function answer(method: string, url: URL): Reply {
  const [resource, id, part] = url.pathname.replace(/^\/v1\//, "").split("/").map(decodeURIComponent);
  const params = url.searchParams;
  if (resource === "certificates" && id?.endsWith(":verify")) {
    if (method !== "POST") return no(405, "Use POST.");
    return verify(id.replace(/:verify$/, ""));
  }
  if (method !== "GET") return no(405, "The examples can only be read.");
  if (resource === "runs" && id) {
    if (part === "passport") return orMissing(examples.passports.find((item) => item.run_id === id));
    if (part === "events") return examples.events[id] ? page(examples.events[id], params) : orMissing(undefined);
    if (part === "result") return orMissing(examples.results[id]);
    if (part === "receipts") return page(examples.claim_receipts.filter((item) => item.run_id === id), params);
  }
  if (part !== undefined) return no(404, "There is no such address.");
  switch (resource) {
    case "passports": return page(matching(examples.passports, params), params);
    case "action-receipts": return page(matching(examples.action_receipts, params), params);
    case "drift-reports": return page(matching(examples.drift_reports, params), params);
    case "assessments":
      return id ? orMissing(examples.assessments.find((item) => item.assessment_id === id)) : page(examples.assessments, params);
    case "certificates":
      return id ? orMissing(examples.certificates.find((item) => certificateOf(item).certificate_id === id)) : page(examples.certificates, params);
    default: return no(404, "There is no such address.");
  }
}

function verify(id: string): Reply {
  const signed = examples.certificates.find((item) => certificateOf(item).certificate_id === id);
  if (!signed) return orMissing(undefined);
  const revocation = examples.revocations.find((item) => item.certificate_id === id) ?? null;
  const { kind, expires_at_ms } = certificateOf(signed);
  const state = revocation ? "revoked" : expires_at_ms <= examples.now_ms ? "expired" : kind === "certificate" ? "valid" : "not_certified";
  const reason = {
    revoked: "It was taken back.", expired: "Its time is over.", valid: "The signature is good, and it was not taken back.",
    not_certified: "The signature is good. It is a baseline and does not certify the version.",
  }[state];
  const answer: Verification = {
    state, reason, kind, expires_at_ms, revocation, checked_at_ms: examples.now_ms, key_id: signed.key_id, certificate_id: id,
    revocations_at_ms: examples.now_ms, schema_version: "plotarmor.verification/v1",
  };
  return ok(answer);
}
