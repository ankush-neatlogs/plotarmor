import { queryOptions, type QueryClient } from "@tanstack/react-query";
import { api, ApiError, MOST, type RunFilter } from "./client.ts";
import type { Event } from "./types.ts";

/** Trying again helps when the service is away or busy. It does not change a refusal. */
export const retry = (count: number, error: Error) =>
  count < 2 && error instanceof ApiError && (error.kind === "offline" || error.kind === "failed");

const OPEN_RUN_MS = 5_000; // how often an unfinished run is read again
const LONG_RUN_MS = 30_000; // the same for one with many events
export const MAX_EVENT_PAGES = 50; // 10,000 events, about 2,000 calls. A longer run says that there is more

type Events = { readonly events: readonly Event[]; readonly more: boolean };

export type WorkRecord = {
  readonly run_id: string;
  readonly passport: import("./types.ts").Passport | null;
  readonly events: readonly Event[];
  readonly missing: boolean;
};

export type Work = readonly WorkRecord[];

async function readEvents(run: string, signal: AbortSignal): Promise<Events> {
  const events: Event[] = [];
  let cursor: string | undefined;
  for (let page = 0; page < MAX_EVENT_PAGES; page += 1) {
    const { records, next_cursor } = await api.events(run, cursor, signal);
    events.push(...records);
    if (next_cursor === null) return { events, more: false };
    cursor = next_cursor;
  }
  return { events, more: true };
}

async function readWork(run: string, signal: AbortSignal): Promise<Work> {
  const records: WorkRecord[] = [];
  const queue = [run];
  const seen = new Set<string>();
  while (queue.length > 0) {
    const runId = queue.shift()!;
    if (seen.has(runId)) continue;
    seen.add(runId);
    let passport: import("./types.ts").Passport;
    try {
      passport = await api.passport(runId, signal);
    } catch (error) {
      if (error instanceof ApiError && error.kind === "not_found") {
        records.push({ run_id: runId, passport: null, events: [], missing: true });
        continue;
      }
      throw error;
    }
    let events: readonly Event[] = [];
    let missing = false;
    try {
      events = (await readEvents(runId, signal)).events;
    } catch (error) {
      if (error instanceof ApiError && error.kind === "not_found") missing = true;
      else throw error;
    }
    records.push({ run_id: runId, passport, events, missing });
    if (passport.parent_run_id) queue.push(passport.parent_run_id);
    queue.push(...passport.child_run_ids);
    queue.push(...events.flatMap((event) => event.body.kind === "delegation" ? [event.body.child_run_id] : []));
  }
  return records;
}

export const queries = {
  demo: () => queryOptions({ queryKey: ["demo"], queryFn: ({ signal }) => api.demo(signal) }),
  passports: (filter: RunFilter, cursor: string | undefined, limit: number) =>
    queryOptions({
      queryKey: ["passports", filter, cursor, limit],
      queryFn: ({ signal }) => api.passports(filter, cursor, limit, signal),
    }),
  passport: (run: string) =>
    queryOptions({
      queryKey: ["run", run, "passport"],
      queryFn: ({ signal }) => api.passport(run, signal),
      refetchInterval: ({ state }) => (state.data && !state.data.final ? OPEN_RUN_MS : false),
    }),
  events: (run: string, open: boolean) =>
    queryOptions<Events>({
      // The passport of an open run is not updated, so its events are read again until it ends. `open`
      // is in the key, so they are read once more after that.
      queryKey: ["run", run, "events", open],
      refetchInterval: ({ state }) => (!open ? false : (state.data?.events.length ?? 0) > 1_000 ? LONG_RUN_MS : OPEN_RUN_MS),
      queryFn: ({ signal }) => readEvents(run, signal),
      placeholderData: (earlier) => earlier,
    }),
  result: (run: string) => queryOptions({ queryKey: ["run", run, "result"], queryFn: ({ signal }) => api.result(run, signal) }),
  receipts: (run: string) =>
    queryOptions({ queryKey: ["run", run, "receipts"], queryFn: ({ signal }) => api.receipts(run, signal) }),
  work: (run: string) => queryOptions({
    queryKey: ["run", run, "work"],
    queryFn: ({ signal }) => readWork(run, signal),
  }),
  newestActions: () => queryOptions({ queryKey: ["actions"], queryFn: ({ signal }) => api.actions(signal) }),
  assessments: (cursor?: string, limit = MOST) =>
    queryOptions({ queryKey: ["assessments", cursor, limit], queryFn: ({ signal }) => api.assessments(cursor, limit, signal) }),
  assessment: (id: string) => queryOptions({ queryKey: ["assessment", id], queryFn: ({ signal }) => api.assessment(id, signal) }),
  /** Null: this result has no joined report, such as one about production. */
  report: (id: string) => queryOptions({
    queryKey: ["report", id],
    queryFn: ({ signal }) => api.report(id, signal).catch((error: unknown) => {
      if (error instanceof ApiError && error.kind === "not_found") return null;
      throw error;
    }),
  }),
  certificates: () => queryOptions({ queryKey: ["certificates"], queryFn: ({ signal }) => api.certificates(signal) }),
  certificate: (id: string) =>
    queryOptions({ queryKey: ["certificate", id], queryFn: ({ signal }) => api.certificate(id, signal) }),
  verify: (id: string) => queryOptions({ queryKey: ["verify", id], queryFn: ({ signal }) => api.verify(id, signal), staleTime: 60_000 }),
  drift: (certificate: string) =>
    queryOptions({ queryKey: ["drift", certificate], queryFn: ({ signal }) => api.drift(certificate, signal) }),
};

export const readAgain = (client: QueryClient) => client.invalidateQueries();
