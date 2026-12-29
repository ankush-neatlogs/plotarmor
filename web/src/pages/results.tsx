import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link } from "@tanstack/react-router";
import { isUnreadable } from "../api/client.ts";
import { queries } from "../api/queries.ts";
import { cause, verdictMark } from "../lib/results.ts";
import { Async, Empty, MarkView, Text, Time, useTitle } from "../ui/parts.ts";
import { Pager } from "../ui/pager.tsx";

const route = getRouteApi("/results");
const PER_PAGE = 25;

export function ResultsPage() {
  useTitle("Results");
  const { cursor } = route.useSearch();
  const query = useQuery(queries.assessments(cursor, PER_PAGE));
  return (
    <>
      <header className="page-head"><h1>Results</h1><p className="lead">Every test before release, and every check of production. Newest first.</p></header>
      <Async query={query} what="the results">
        {({ records, next_cursor }) => (
          <>
            {records.length === 0 && <Empty title="No results yet"><p>Run <code>plotarmor assess</code> to test an agent.</p></Empty>}
            <ul className="results">
              {records.map((item) => isUnreadable(item)
                ? <li key={item.file} className="unreadable"><MarkView mark={{ text: "Could not be read", icon: "missing", tone: "missing" }} /><div><h2><Text>{item.file}</Text></h2><p><Text>{item.message}</Text></p></div></li>
                : (
                <li key={item.assessment_id}>
                  <MarkView mark={verdictMark(item)} />
                  <div>
                    <h2><Link to="/results/$resultId" params={{ resultId: item.assessment_id }}><Text>{item.agent.name}</Text>, version <Text>{item.agent.version}</Text></Link></h2>
                    <p><Text>{cause(item)}</Text></p>
                  </div>
                  <p className="quiet">{item.plane === "build" ? "Before release" : "In production"}<br /><Time at={item.created_at_ms} ago /></p>
                </li>
                ))}
            </ul>
            <Pager from="/results" next={next_cursor} cursor={cursor} shown={records.length} what="result" />
          </>
        )}
      </Async>
    </>
  );
}
