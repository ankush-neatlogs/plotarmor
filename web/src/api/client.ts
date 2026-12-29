// The one way to the PlotArmor service. docs/architecture.md, section 10, lists the resources.
import type {
  ActionReceipt, Assessment, Certificate, ClaimReceipt, DriftReport, Event, Passport, RunResult,
  UnverifiedCertificate, Verification,
} from "./types.ts";
import type { Demo } from "../lib/demo.ts";
import type { Report } from "../lib/report.ts";

export const EVENTS_PER_PAGE = 200; // the most that the service gives at once
export const MOST = 200;

export type UnreadableRecord = {
  readonly unreadable: true;
  readonly file: string;
  readonly message: string;
};

export const isUnreadable = (value: unknown): value is UnreadableRecord =>
  typeof value === "object" && value !== null && (value as { unreadable?: unknown }).unreadable === true;
export type Page<T> = { readonly records: readonly T[]; readonly next_cursor: string | null };
export type Kind = "offline" | "no_key" | "not_permitted" | "not_found" | "refused" | "failed" | "unreadable";

export class ApiError extends Error {
  readonly kind: Kind;
  constructor(kind: Kind, message: string) {
    super(message);
    this.kind = kind;
  }
}

// --- The key -------------------------------------------------------------------------------------
// The key stays in this tab: it is gone when the tab closes, and it is never part of an address.

const KEY = "plotarmor.key";
export const hasKey = () => sessionStorage.getItem(KEY) !== null;
export function setKey(key: string | null) {
  if (key) sessionStorage.setItem(KEY, key);
  else sessionStorage.removeItem(KEY);
}

// --- Requests ------------------------------------------------------------------------------------

type Params = Readonly<Record<string, string | number | undefined>>;

async function send<T>(method: "GET" | "POST", path: string, params: Params, signal?: AbortSignal): Promise<T> {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) if (value !== undefined && value !== "") query.set(name, String(value));
  const headers = new Headers({ Accept: "application/json" });
  const key = sessionStorage.getItem(KEY);
  if (key) {
    try {
      headers.set("Authorization", `Bearer ${key}`);
    } catch {
      throw new ApiError("no_key", "The key holds characters that a key cannot have.");
    }
  }
  let response: Response;
  let text: string;
  try {
    response = await fetch(`/v1${path}${query.size ? `?${query}` : ""}`, { method, headers, ...(signal && { signal }) });
    text = await response.text();
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError("offline", "PlotArmor did not answer. Check your connection and that the service runs.");
  }
  if (!response.ok) throw failure(response.status, text);
  try {
    return parseJson(text) as T;
  } catch {
    throw new ApiError("unreadable", "The answer of the service is not JSON.");
  }
}

function failure(status: number, text: string): ApiError {
  let said = "";
  try {
    const message = (JSON.parse(text) as { error?: { message?: unknown } }).error?.message;
    if (typeof message === "string") said = message;
  } catch {
    // An error page of something in between. Its text would not help anyone.
  }
  if (status === 401) return new ApiError("no_key", said || "The service needs a key.");
  if (status === 403) return new ApiError("not_permitted", said || "Your key may not read this.");
  if (status === 404) return new ApiError("not_found", said || "There is no such record in this project.");
  if (status < 500) return new ApiError("refused", said || `The service refused the request (${status}).`);
  return new ApiError("failed", said || `The service failed (${status}).`);
}

/** Keep a whole number exactly as it was sent when JavaScript would round it, such as a long id. */
export function parseJson(text: string): unknown {
  const raw = JSON as unknown as { rawJSON?: (text: string) => unknown };
  type Reviver = (this: unknown, key: string, value: unknown, context?: { source?: string }) => unknown;
  const keep: Reviver = (_key, value, context) =>
    typeof value === "number" && !Number.isSafeInteger(value) && raw.rawJSON && /^-?\d+$/.test(context?.source ?? "")
      ? raw.rawJSON(context!.source!)
      : value;
  return JSON.parse(text, keep);
}

const id = encodeURIComponent;

export type RunFilter = {
  readonly agent?: string | undefined;
  readonly version?: string | undefined;
  readonly plane?: "build" | "production" | undefined;
  readonly state?: "open" | "ended" | undefined;
};

export const api = {
  /** Only `plotarmor show` and `plotarmor demo --serve` have it, for a directory that a demo filled. */
  demo: (signal?: AbortSignal) => send<Demo>("GET", "/demo", {}, signal),
  passports: (filter: RunFilter, cursor: string | undefined, limit: number, signal?: AbortSignal) =>
    send<Page<Passport | UnreadableRecord>>("GET", "/passports", {
      "agent.name": filter.agent, "agent.version": filter.version, plane: filter.plane,
      final: filter.state && String(filter.state === "ended"), cursor, limit,
    }, signal),
  passport: (run: string, signal?: AbortSignal) => send<Passport>("GET", `/runs/${id(run)}/passport`, {}, signal),
  events: (run: string, cursor: string | undefined, signal?: AbortSignal) =>
    send<Page<Event>>("GET", `/runs/${id(run)}/events`, { cursor, limit: EVENTS_PER_PAGE }, signal),
  result: (run: string, signal?: AbortSignal) => send<RunResult>("GET", `/runs/${id(run)}/result`, {}, signal),
  receipts: (run: string, signal?: AbortSignal) => send<Page<ClaimReceipt>>("GET", `/runs/${id(run)}/receipts`, {}, signal),
  actions: (signal?: AbortSignal) => send<Page<ActionReceipt>>("GET", "/action-receipts", { limit: MOST }, signal),
  assessments: (cursor: string | undefined, limit: number, signal?: AbortSignal) =>
    send<Page<Assessment | UnreadableRecord>>("GET", "/assessments", { cursor, limit }, signal),
  assessment: (assessment: string, signal?: AbortSignal) => send<Assessment>("GET", `/assessments/${id(assessment)}`, {}, signal),
  report: (assessment: string, signal?: AbortSignal) => send<Report>("GET", `/assessments/${id(assessment)}/report`, {}, signal),
  certificates: async (signal?: AbortSignal): Promise<Page<Certificate | UnreadableRecord>> => {
    const page = await send<Page<UnverifiedCertificate | UnreadableRecord>>("GET", "/certificates", { limit: MOST }, signal);
    return { ...page, records: page.records.map((item) => isUnreadable(item) ? item : read(item)) };
  },
  certificate: async (certificate: string, signal?: AbortSignal) => {
    const signed = await send<UnverifiedCertificate>("GET", `/certificates/${id(certificate)}`, {}, signal);
    return { signed, certificate: read(signed) };
  },
  verify: (certificate: string, signal?: AbortSignal) =>
    send<Verification>("POST", `/certificates/${id(certificate)}:verify`, {}, signal),
  drift: (certificate: string, signal?: AbortSignal) =>
    send<Page<DriftReport>>("GET", "/drift-reports", { certificate_id: certificate, limit: MOST }, signal),
};

/** What the payload says, which anyone can write. A page may call it certified only after `verify`. */
const read = (signed: UnverifiedCertificate) => parseJson(signed.payload) as Certificate;
