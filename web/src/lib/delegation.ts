import type { Delegation, Event, Passport, Request } from "../api/types.ts";
import type { Work } from "../api/queries.ts";
import { readRun, type ActionItem, type RunView } from "./run.ts";

export type DelegationNode = {
  readonly run_id: string;
  readonly passport: Passport | null;
  readonly view: RunView | null;
  readonly missing: boolean;
  readonly parent_run_id: string | null;
  readonly started_by: Delegation | null;
  readonly children: readonly string[];
  readonly requests: readonly Request[];
  readonly calls: number | null;
  readonly call_tools: readonly string[];
  readonly write_tools: readonly string[];
  readonly writes: number | null;
};

export type DuplicateWrite = {
  readonly tool: string;
  readonly identity: Readonly<Record<string, unknown>>;
  readonly run_ids: readonly string[];
};

export type DelegationGraph = {
  readonly root_run_id: string;
  readonly nodes: readonly DelegationNode[];
  readonly duplicates: readonly DuplicateWrite[];
};

const delegationEvents = (work: Work) => work.flatMap((record) => record.events
  .filter((event): event is Event & { readonly body: Delegation } => event.body.kind === "delegation")
  .map((event) => ({ child: event.body.child_run_id, delegation: event.body })));

const madeWrites = (view: RunView): readonly ActionItem[] => view.items.filter((item): item is ActionItem =>
  item.kind === "action" && item.writes && item.identity !== null && item.attempts.some((attempt) =>
    attempt.did.kind === "wrote" && attempt.did.effects.length > 0));

const writeKey = (tool: string, identity: Readonly<Record<string, unknown>>) =>
  `${tool}:${JSON.stringify(Object.entries(identity).toSorted(([a], [b]) => a.localeCompare(b)))}`;

export function delegationGraph(work: Work, focusRunId: string): DelegationGraph {
  const records = new Map(work.map((record) => [record.run_id, record]));
  const links = new Map(delegationEvents(work).map(({ child, delegation }) => [child, delegation]));
  let root = focusRunId;
  const walked = new Set<string>();
  while (!walked.has(root)) {
    walked.add(root);
    const parent = records.get(root)?.passport?.parent_run_id;
    if (!parent || !records.has(parent)) break;
    root = parent;
  }

  const ids = new Set<string>([root]);
  const childrenOf = (runId: string) => {
    const record = records.get(runId);
    const declared = record?.passport?.child_run_ids ?? [];
    const events = delegationEvents(work).filter((item) => record?.events.some((event) =>
      event.body.kind === "delegation" && event.body.child_run_id === item.child)).map((item) => item.child);
    return [...new Set([...declared, ...events])];
  };
  const queue = [root];
  while (queue.length) {
    const parent = queue.shift()!;
    for (const child of childrenOf(parent)) {
      if (ids.has(child)) continue;
      ids.add(child);
      queue.push(child);
    }
  }

  const nodes: DelegationNode[] = [];
  const writes = new Map<string, { tool: string; identity: Readonly<Record<string, unknown>>; run_ids: Set<string> }>();
  for (const runId of ids) {
    const record = records.get(runId);
    const view = record && record.events.length > 0 ? readRun(record.events) : null;
    const actions = view ? madeWrites(view) : [];
    for (const action of actions) {
      const identity = action.identity!;
      const key = writeKey(action.tool, identity);
      const duplicate = writes.get(key) ?? { tool: action.tool, identity, run_ids: new Set<string>() };
      duplicate.run_ids.add(runId);
      writes.set(key, duplicate);
    }
    nodes.push({
      run_id: runId,
      passport: record?.passport ?? null,
      view,
      missing: record === undefined || record.missing || view === null,
      parent_run_id: record?.passport?.parent_run_id ?? null,
      started_by: links.get(runId) ?? null,
      children: childrenOf(runId),
      requests: view?.start?.body.context.requests ?? [],
      calls: view ? view.events.filter((event) => event.body.kind === "tool_call").length : null,
      call_tools: view ? [...new Set(view.events.flatMap((event) => event.body.kind === "tool_call" ? [event.body.tool] : []))] : [],
      write_tools: actions.map((action) => action.tool),
      writes: view ? actions.length : null,
    });
  }
  const order = (runId: string) => nodes.find((node) => node.run_id === runId)?.view?.start?.seq ?? Number.MAX_SAFE_INTEGER;
  nodes.sort((a, b) => a.run_id === root ? -1 : b.run_id === root ? 1 : order(a.run_id) - order(b.run_id));
  return {
    root_run_id: root,
    nodes,
    duplicates: [...writes.values()]
      .filter((item) => item.run_ids.size > 1)
      .map((item) => ({ ...item, run_ids: [...item.run_ids] })),
  };
}

export function graphChildren(graph: DelegationGraph, parent: string): readonly DelegationNode[] {
  const node = graph.nodes.find((item) => item.run_id === parent);
  return (node?.children ?? []).map((runId) => graph.nodes.find((item) => item.run_id === runId)).filter((item): item is DelegationNode => item !== undefined);
}
