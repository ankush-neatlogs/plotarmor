import { useQueries, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { getRouteApi, Link, useNavigate } from "@tanstack/react-router";
import type { FormEvent } from "react";
import type { RunFilter } from "../api/client.ts";
import { ApiError, isUnreadable } from "../api/client.ts";
import { queries } from "../api/queries.ts";
import type { Passport, RunResult } from "../api/types.ts";
import { duration } from "../lib/format.ts";
import { shortIds } from "../lib/text.ts";
import { mainFinding } from "../lib/results.ts";
import { inWords, look, SECTION, SECTION_NAME, VERDICT } from "../lib/words.ts";
import { Async, Empty, Icon, MarkView, Text, Time, useTitle } from "../ui/parts.ts";
import { Pager } from "../ui/pager.tsx";

const route = getRouteApi("/runs");
const PER_PAGE = 20;

export function RunsPage() {
  useTitle("Runs");
  const { cursor, ...filter } = route.useSearch();
  const query = useQuery(queries.passports(filter, cursor, PER_PAGE));
  const filtered = Object.values(filter).some(Boolean);
  return (
    <>
      <header className="page-head"><h1>Runs</h1><p className="lead">One line for each time that an agent did a task. Newest first.</p></header>
      <Filters key={JSON.stringify(filter)} filter={filter} filtered={filtered} />
      <Async query={query} what="the runs">
        {({ records, next_cursor }) => records.length === 0
          ? filtered || cursor
            ? <Empty title="No run fits"><p>Change the filter, or <Link to="/runs">show all runs</Link>.</p></Empty>
            : <Empty title="No runs yet"><p>Wrap the tools of an agent with PlotArmor and run it once.</p></Empty>
          : <><UnreadableRows records={records} /><RunTable runs={records.filter((item): item is Passport => !isUnreadable(item))} /><Pager from="/runs" next={next_cursor} cursor={cursor} shown={records.length} what="run" /></>}
      </Async>
    </>
  );
}

function UnreadableRows({ records }: { records: readonly (Passport | { readonly unreadable: true; readonly file: string; readonly message: string })[] }) {
  const damaged = records.filter(isUnreadable);
  if (damaged.length === 0) return null;
  return <ul className="results unreadable-list">{damaged.map((item) => <li key={item.file}><MarkView mark={{ text: "Could not be read", icon: "missing", tone: "missing" }} /><div><h2><Text>{item.file}</Text></h2><p><Text>{item.message}</Text></p></div></li>)}</ul>;
}

function Filters({ filter, filtered }: { filter: RunFilter; filtered: boolean }) {
  const navigate = useNavigate();
  const apply = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const text = (name: string) => String(data.get(name) ?? "").trim() || undefined;
    void navigate({ to: "/runs", search: { agent: text("agent"), version: text("version"), plane: text("plane") as RunFilter["plane"], state: text("state") as RunFilter["state"] } });
  };
  return (
    <form className="filters" onSubmit={apply} role="search" aria-label="Filter runs">
      <div><label htmlFor="agent">Agent</label><input id="agent" name="agent" defaultValue={filter.agent} placeholder="any" spellCheck={false} autoComplete="off" /></div>
      <div><label htmlFor="version">Version</label><input id="version" name="version" defaultValue={filter.version} placeholder="any" spellCheck={false} autoComplete="off" /></div>
      <div><label htmlFor="plane">Where</label>
        <select id="plane" name="plane" defaultValue={filter.plane ?? ""}><option value="">Everywhere</option><option value="build">Before release</option><option value="production">In production</option></select></div>
      <div><label htmlFor="state">State</label>
        <select id="state" name="state" defaultValue={filter.state ?? ""}><option value="">Any</option><option value="open">Still running</option><option value="ended">Ended</option></select></div>
      <div className="filter-actions"><button type="submit">Show</button>{filtered && <Link to="/runs">Clear</Link>}</div>
    </form>
  );
}

function RunTable({ runs }: { runs: readonly Passport[] }) {
  // A passport does not hold the result, so each finished run on this page is asked for its own.
  const results = useQueries({ queries: runs.map((run) => ({ ...queries.result(run.run_id), enabled: run.final })) });
  return (
    // The roles are said out loud, because a narrow screen lays the cells out in another way.
    <table className="runs" role="table" aria-label="Runs">
      <thead role="rowgroup"><tr role="row">{["Run", "Agent", "Result", "On record", "Started"].map((name) => <th key={name} scope="col" role="columnheader">{name}</th>)}</tr></thead>
      <tbody role="rowgroup">
        {runs.map((run, index) => (
          <tr key={run.run_id} role="row">
            <th scope="row" role="rowheader"><Link to="/runs/$runId" params={{ runId: run.run_id }}><span title={run.run_id}><Text>{shortIds(run.run_id)}</Text></span></Link>
              {run.parent_run_id && <span className="quiet"><Icon name="fork" /> part of another run</span>}</th>
            <td role="cell"><Text>{run.agent.name}</Text><span className="quiet">version <Text>{run.agent.version}</Text>, {run.plane === "build" ? "before release" : "in production"}</span></td>
            <td role="cell"><Result run={run} query={results[index]!} /></td>
            <td role="cell"><OnRecord run={run} /></td>
            <td role="cell"><Time at={run.started_at_ms} ago /><span className="quiet">{run.ended_at_ms !== null && run.started_at_ms !== null ? `took ${duration(run.ended_at_ms - run.started_at_ms)}` : run.final ? "end not recorded" : "still running"}</span></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Result({ run, query }: { run: Passport; query: UseQueryResult<RunResult> }) {
  if (!run.final) return <MarkView mark={{ text: "Not finished", icon: "clock", tone: "missing" }} />;
  if (query.data) {
    const open = mainFinding(query.data);
    return <><MarkView mark={look(VERDICT, query.data.verdict)} />{open && <span className="quiet"><Text>{inWords(open.check, open.status, open.subject)}</Text></span>}</>;
  }
  if (query.isError) return <MarkView mark={{ text: query.error instanceof ApiError && query.error.kind === "not_found" ? "No result" : "Could not be read", icon: "missing", tone: "missing" }} />;
  return <span className="quiet">Reading</span>;
}

/** What is not on record, by name. Nothing is said to be complete before the run has ended. */
function OnRecord({ run }: { run: Passport }) {
  if (!run.final) return <span className="quiet">Known when it ends</span>;
  const gaps = run.sections.filter((section) => section.state === "missing" || section.state === "conflicting");
  if (gaps.length === 0) return <MarkView mark={{ text: "All on record", icon: "check", tone: "plain" }} />;
  return (
    <ul className="gaps">{gaps.map((section) => <li key={section.name}><MarkView mark={{ ...look(SECTION, section.state), text: SECTION_NAME[section.name] ?? section.name }} />
      <span className="visually-hidden"> {section.state}</span></li>)}</ul>
  );
}
