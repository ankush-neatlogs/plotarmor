// The events of a ToolCert run: PlotArmor itself calls a tool on purpose, one probe after the other. A
// message with `about` begins a probe, and one with `observed` says what changed.
import type { Event, ToolCall, ToolResult } from "../api/types.ts";

type Change = { readonly record: string; readonly kind: "added" | "removed" | "changed" };

export type Probe = {
  readonly seq: number;
  readonly about: string;
  readonly calls: readonly { readonly call: ToolCall; readonly result: ToolResult | null }[];
  /** Null: nobody looked after this probe. */
  readonly changes: readonly Change[] | null;
  readonly to: number; // the last event of the probe
};

export type ToolTest = { readonly tool: string; readonly calls: number; readonly probes: readonly Probe[] };

const isObject = (value: unknown): value is Readonly<Record<string, unknown>> => typeof value === "object" && value !== null && !Array.isArray(value);

/** Null for the run of an agent. */
export function readToolTest(events: readonly Event[]): ToolTest | null {
  const start = events[0]?.body;
  const told = (event: Event) => (event.body.kind === "message" && isObject(event.body.content.value) ? event.body.content.value : null);
  if (start?.kind !== "run_started" || !String(told(events[1] ?? events[0]!)?.format ?? "").startsWith("plotarmor.toolcert-events/")) return null;

  const results = new Map(events.flatMap(({ body }) => (body.kind === "tool_result" ? [[body.call_id, body] as const] : [])));
  const probes: { seq: number; about: string; calls: Probe["calls"][number][]; changes: Change[] | null; to: number }[] = [];
  let calls = 0;
  for (const event of events) {
    const said = told(event);
    if (typeof said?.about === "string") probes.push({ seq: event.seq, about: said.about, calls: [], changes: null, to: event.seq });
    const probe = probes.at(-1);
    if (!probe) continue;
    if (event.body.kind === "tool_call") {
      calls += 1;
      probe.calls.push({ call: event.body, result: results.get(event.body.call_id) ?? null });
    }
    if (isObject(said?.observed) && Array.isArray(said.observed.changed)) probe.changes = said.observed.changed.filter(isObject).map(change);
    if (event.body.kind !== "run_ended") probe.to = event.seq;
  }
  return { tool: start.tools[0]?.name ?? "a tool", calls, probes: probes.filter((probe) => probe.calls.length > 0) };
}

const change = (item: Readonly<Record<string, unknown>>): Change => ({
  record: String(item.record), kind: item.before === null ? "added" : item.after === null ? "removed" : "changed",
});
