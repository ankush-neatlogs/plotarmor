import { queryOptions, type QueryClient } from "@tanstack/react-query";
import { api, ApiError, MOST, type RunFilter } from "./client.ts";
import type { Event } from "./types.ts";

/** Trying again helps when the service is away or busy. It does not change a refusal. */
export const retry = (count: number, error: Error) =>
  count < 2 && error instanceof ApiError && (error.kind === "offline" || error.kind === "failed");

const OPEN_RUN_MS = 5_000; // how often an unfinished run is read again
export const MAX_EVENT_PAGES = 10; // 2,000 events. A longer run says that there is more

export const queries = {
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
    queryOptions({
      // The passport of an open run is not updated, so its events are read again until it ends. `open`
      // is in the key, so they are read once more after that.
      queryKey: ["run", run, "events", open],
      refetchInterval: open ? OPEN_RUN_MS : false,
      queryFn: async ({ signal }) => {
        const events: Event[] = [];
        let cursor: string | undefined;
        for (let page = 0; page < MAX_EVENT_PAGES; page += 1) {
          const { records, next_cursor } = await api.events(run, cursor, signal);
          events.push(...records);
          if (next_cursor === null) return { events, more: false };
          cursor = next_cursor;
        }
        return { events, more: true };
      },
      placeholderData: (earlier) => earlier,
    }),
  result: (run: string) => queryOptions({ queryKey: ["run", run, "result"], queryFn: ({ signal }) => api.result(run, signal) }),
  receipts: (run: string) =>
    queryOptions({ queryKey: ["run", run, "receipts"], queryFn: ({ signal }) => api.receipts(run, signal) }),
  assessments: (cursor?: string, limit = MOST) =>
    queryOptions({ queryKey: ["assessments", cursor, limit], queryFn: ({ signal }) => api.assessments(cursor, limit, signal) }),
  assessment: (id: string) => queryOptions({ queryKey: ["assessment", id], queryFn: ({ signal }) => api.assessment(id, signal) }),
  certificates: () => queryOptions({ queryKey: ["certificates"], queryFn: ({ signal }) => api.certificates(signal) }),
  certificate: (id: string) =>
    queryOptions({ queryKey: ["certificate", id], queryFn: ({ signal }) => api.certificate(id, signal) }),
  verify: (id: string) => queryOptions({ queryKey: ["verify", id], queryFn: ({ signal }) => api.verify(id, signal), staleTime: 60_000 }),
  drift: (certificate: string) =>
    queryOptions({ queryKey: ["drift", certificate], queryFn: ({ signal }) => api.drift(certificate, signal) }),
};

export const readAgain = (client: QueryClient) => client.invalidateQueries();
