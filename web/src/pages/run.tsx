import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link } from "@tanstack/react-router";
import { useMemo } from "react";
import { queries } from "../api/queries.ts";
import type { Event, Finding, Passport, RunResult } from "../api/types.ts";
import { between, duration, money, number, times } from "../lib/format.ts";
import { callNames, headline, readRun } from "../lib/run.ts";
import { isOpen } from "../lib/results.ts";
import { readToolTest } from "../lib/tooltest.ts";
import { readable, shortIds, withAmounts, withNames } from "../lib/text.ts";
import { inWords, look, SECTION, SECTION_NAME, STATUS, VERDICT } from "../lib/words.ts";
import { Async, Details, Fact, Facts, Json, MarkView, Missing, Pointers, Problem, Sentence, Text, Time, useTitle, Value } from "../ui/parts.ts";
import { ToolTestTable } from "../ui/tooltest.tsx";
import { useHash } from "../ui/hash.ts";
import { Timeline } from "../ui/timeline.tsx";

const route = getRouteApi("/runs/$runId");

export function RunPage() {
  const { runId } = route.useParams();
  const passport = useQuery(queries.passport(runId));
  return <Async query={passport} what="this run" whole>{(data) => <RunView key={data.run_id} passport={data} />}</Async>;
}

function RunView({ passport }: { passport: Passport }) {
  const { run_id: runId, final } = passport;
  const events = useQuery(queries.events(runId, !final));
  const checked = final && passport.result_sha256 !== null;
  const result = useQuery({ ...queries.result(runId), enabled: checked });
  const receipts = useQuery({ ...queries.receipts(runId), enabled: final });
  const view = useMemo(() => events.data && readRun(events.data.events, events.data.more), [events.data]);
  const context = view?.start?.body.context;
  const settled = view && (!checked || !result.isPending);
  const names = useMemo(() => (view ? callNames(view) : new Map<string, string>()), [view]);
  const test = useMemo(() => view && readToolTest(view.events), [view]);
  const first = !settled ? null : test
    ? { text: `PlotArmor called ${test.tool} ${times(test.calls)} to test it.`, more: "What this proves is in the result that this test belongs to." }
    : headline(view, passport, result.data ?? null);
  useTitle(first?.text ?? "Run");
  useHash(Boolean(settled));
  return (
    <article>
      <header className="run-head">
        <div>
          <p className="over"><Link to="/runs">Runs</Link> · <span className="value"><Text>{runId}</Text></span></p>
          <h1>{first ? <Sentence>{first.text}</Sentence> : events.isError ? "The records of this run cannot be shown." : "Reading the records"}</h1>
          {first?.more && <p className="lead"><Text>{first.more}</Text></p>}
        </div>
        <Facts>
          {!test && <Fact name="Result"><Verdict passport={passport} result={result.data} failed={result.isError} /></Fact>}
          <Fact name="Agent">{test ? <Text>{passport.agent.name}</Text> : <Link to="/runs" search={{ agent: passport.agent.name }}><Text>{passport.agent.name}</Text></Link>}, version <span className="version"><Text>{passport.agent.version}</Text></span></Fact>
          <Fact name="Where">{passport.plane === "build" ? "Before release" : "In production"}{context && `, ${context.mode === "guard" ? "guard mode" : "only watched"}`}</Fact>
          <Fact name="Started"><Time at={passport.started_at_ms} /></Fact>
          <Fact name="Took">{passport.ended_at_ms === null || passport.started_at_ms === null ? (passport.final ? "Not recorded" : "Still running") : duration(passport.ended_at_ms - passport.started_at_ms)}</Fact>
          {context?.synthetic && <Fact name="Data">Made up, for a test</Fact>}
        </Facts>
      </header>

      {final && !test && <OnRecord passport={passport} />}

      <section className="section" aria-labelledby="happened">
        <h2 id="happened">What happened</h2>
        <Async query={events} what="the records of this run">
          {({ more }) => (
            <>
              {receipts.isError && <Problem error={receipts.error} what="the checked statements" again={() => void receipts.refetch()} />}
              {test ? <ToolTestTable test={test} /> : <Timeline view={view!} receipts={receipts.data?.records ?? null} open={!final} />}
              {more && <Missing>This run is longer than what is shown. Only {number(view!.events.length)} of its records are here, so what happened cannot be counted.</Missing>}
            </>
          )}
        </Async>
      </section>

      <Family passport={passport} />

      {final && !test && (
        <section className="section" aria-labelledby="checks">
          <h2 id="checks">Checks</h2>
          {checked ? <Async query={result} what="the checks">{(data) => <Findings result={data} names={names} />}</Async> : <Missing>No rule has checked this run.</Missing>}
        </section>
      )}

      {view && <AllEvents events={view.events} />}
      <About passport={passport} />
    </article>
  );
}

function Verdict({ passport, result, failed }: { passport: Passport; result: RunResult | undefined; failed: boolean }) {
  if (!passport.final) return <MarkView mark={{ text: "Not finished", icon: "clock", tone: "missing" }} />;
  if (result) return <MarkView mark={look(VERDICT, result.verdict)} />;
  if (passport.result_sha256 === null) return <MarkView mark={{ text: "No result", icon: "missing", tone: "missing" }} />;
  return failed ? <MarkView mark={{ text: "Could not be read", icon: "missing", tone: "missing" }} /> : <>Reading</>;
}

const OnRecord = ({ passport }: { passport: Passport }) => passport.sections.every((section) => section.state === "recorded" || section.state === "none") ? (
  <p className="on-record-all"><MarkView mark={{ text: "Complete", icon: "check", tone: "plain" }} /> <span className="quiet">Everything that this run should leave behind is on record.</span></p>
) : (
  <section className="on-record" aria-label="What is on record">
    <ul>
      {passport.sections.map((section) => (
        <li key={section.name} data-state={section.state}>
          <span className="on-record-name">{SECTION_NAME[section.name] ?? readable(section.name)}</span>
          <MarkView mark={look(SECTION, section.state)} />
          {section.missing.length > 0 && <span className="quiet"><Text>{section.missing.join(", ")}</Text></span>}
        </li>
      ))}
    </ul>
  </section>
);

/** The runs that belong to the same piece of work. A graph of them is UI-011. */
function Family({ passport }: { passport: Passport }) {
  const { parent_run_id: parent, child_run_ids: children } = passport;
  if (!parent && children.length === 0) return null;
  const to = (run: string) => <Link to="/runs/$runId" params={{ runId: run }}><Text>{run}</Text></Link>;
  return (
    <section className="section" aria-labelledby="family">
      <h2 id="family">Agents that worked together</h2>
      <ul className="family">
        {parent && <li><span className="quiet">Started by</span> {to(parent)}</li>}
        <li aria-current="true"><span className="quiet">This run</span> <Text>{passport.agent.name}</Text></li>
        {children.map((run) => <li key={run} className="child"><span className="quiet">Started</span> {to(run)}</li>)}
      </ul>
    </section>
  );
}

function Findings({ result, names }: { result: RunResult; names: ReadonlyMap<string, string> }) {
  const open = result.findings.filter((finding) => isOpen(finding.status));
  const rest = result.findings.filter((finding) => !isOpen(finding.status));
  const { economics } = result;
  return (
    <>
      {open.length > 0 && <ul className="checks">{open.map((finding, index) => <FindingRow key={index} finding={finding} names={names} />)}</ul>}
      <Details summary={open.length ? `${rest.length} checks were met or do not apply` : `All ${rest.length} checks were met or do not apply`}>
        {() => <ul className="checks">{rest.map((finding, index) => <FindingRow key={index} finding={finding} names={names} />)}</ul>}
      </Details>
      <h3>Cost</h3>
      {economics.total_microusd === null
        ? <Missing>Unknown. The usage of this run is not fully on record.</Missing>
        : <Facts>
            <Fact name="Total">{money(economics.total_microusd)}</Fact>
            <Fact name="For retries">{money(economics.retry_microusd)}</Fact>
            <Fact name="For duplicates">{result.actions.some((action) => action.requested === null) ? "unknown" : money(economics.duplicate_microusd)}</Fact>
            <Fact name="Limit for one success">{economics.limit_microusd === null ? "none set" : money(economics.limit_microusd)}</Fact>
          </Facts>}
      <p className="quiet"><Text>{result.scope_note}</Text></p>
    </>
  );
}

const FindingRow = ({ finding, names }: { finding: Finding; names: ReadonlyMap<string, string> }) => (
  <li className="check">
    <div className="check-mark"><MarkView mark={look(STATUS, finding.status)} /></div>
    <div className="check-body">
      <h3><Text>{inWords(finding.check, finding.status, finding.subject)}</Text>{!finding.required && <span className="quiet"> not required</span>}</h3>
      <p><Text>{withAmounts(withNames(finding.summary, names))}</Text></p>
      {finding.missing.length > 0 && <Missing>Missing: <Text>{finding.missing.join(", ")}</Text></Missing>}
      {finding.evidence.length > 0 && <Details summary={`Evidence (${finding.evidence.length})`}>{() => <Pointers items={finding.evidence} />}</Details>}
    </div>
  </li>
);

const EVENT: Record<Event["body"]["kind"], string> = {
  run_started: "Run started", tool_added: "Tool added", message: "Message", tool_call: "Tool called", tool_result: "Tool result", shield_decision: "PlotArmor decided",
  fault_applied: "Fault", model_usage: "Model turn", delegation: "Sub-agent started", effects_before: "Target system read before the run", effects_read: "Target system read", run_ended: "Run ended",
};

function AllEvents({ events }: { events: readonly Event[] }) {
  const began = events[0]?.at_ms;
  return (
    <section className="section" aria-labelledby="records">
      <h2 id="records">All records</h2>
      <p className="quiet">Everything above is worked out from these {number(events.length)} records.</p>
      <ol className="events" data-long={events.length > 500 || undefined}>
        {events.map((event) => (
          <li key={event.seq}>
            <Details id={`event-${event.seq}`} summary={<><span className="seq">{event.seq}</span> {EVENT[event.body.kind] ?? readable(event.body.kind)}
              {"call_id" in event.body && event.body.call_id && <span className="quiet"> <Text>{shortIds(event.body.call_id)}</Text></span>}
              <span className="event-at">{duration(between(began, event.at_ms))}</span></>}>
              {() => <Json value={event} label={`Record ${event.seq}`} />}
            </Details>
          </li>
        ))}
      </ol>
    </section>
  );
}

const About = ({ passport }: { passport: Passport }) => (
  <section className="section" aria-labelledby="about">
    <h2 id="about">The passport of this run</h2>
    <p className="quiet">A passport lists what is on record about one run, with a hash of all of it. If a record is changed later, the hash no longer fits.</p>
    <Facts>
      <Fact name="Records">{passport.final ? number(passport.last_seq) : "Counted when the run ends"}{passport.lost_events > 0 && `, and ${number(passport.lost_events)} lost`}</Fact>
      <Fact name="Compared with">{passport.certificate_id ? <Link to="/certificates/$certificateId" params={{ certificateId: passport.certificate_id }}><Text>{passport.certificate_id}</Text></Link> : "No certificate"}</Fact>
      <Fact name="Hash of all records">{passport.events_sha256 ? <Value value={passport.events_sha256} /> : "Made when the run ends"}</Fact>
      {passport.result_sha256 && <Fact name="Hash of the result"><Value value={passport.result_sha256} /></Fact>}
      <Fact name="Project"><Value value={passport.project_id} /></Fact>
    </Facts>
  </section>
);
