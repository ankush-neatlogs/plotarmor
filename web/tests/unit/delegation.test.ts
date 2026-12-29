import { describe, expect, it } from "vitest";
import { examples } from "../../mock/api.ts";
import type { Event, Passport } from "../../src/api/types.ts";
import type { Work } from "../../src/api/queries.ts";
import { delegationGraph } from "../../src/lib/delegation.ts";

const work = (ids: readonly string[]): Work => ids.map((run_id) => ({
  run_id,
  passport: examples.passports.find((item) => item.run_id === run_id) as Passport | undefined ?? null,
  events: (examples.events[run_id] ?? []) as Event[],
  missing: false,
}));

describe("delegation graph", () => {
  it("joins every agent in one trace and marks the repeated write", () => {
    const graph = delegationGraph(work(["run-trip-5530", "run-trip-5530-notify", "run-trip-5530-audit"]), "run-trip-5530");
    expect(graph.nodes.map((node) => node.run_id)).toEqual([
      "run-trip-5530",
      "run-trip-5530-notify",
      "run-trip-5530-audit",
    ]);
    expect(graph.nodes.map((node) => node.calls)).toEqual([1, 2, 1]);
    expect(graph.nodes.map((node) => node.writes)).toEqual([1, 1, 1]);
    expect(graph.nodes.map((node) => node.call_tools)).toEqual([["reserve_room"], ["reserve_room", "send_email"], ["reserve_room"]]);
    expect(graph.duplicates).toEqual([
      { tool: "reserve_room", identity: { booking_ref: "trip-5530" }, run_ids: ["run-trip-5530", "run-trip-5530-audit"] },
    ]);
  });

  it("keeps a delegated agent with no passport as a visible missing node", () => {
    const graph = delegationGraph(work(["run-trip-5530", "run-trip-5530-notify"]), "run-trip-5530");
    const missing = graph.nodes.find((node) => node.run_id === "run-trip-5530-audit");
    expect(missing).toMatchObject({ run_id: "run-trip-5530-audit", missing: true, started_by: { child_agent: "booking-auditor" } });
  });
});
