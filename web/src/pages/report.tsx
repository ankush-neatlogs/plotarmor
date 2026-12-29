// The joined report: the verdict, one sentence for each of the six areas, and under each of them its
// evidence. The sentences are those of `plotarmor assess`, word for word.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { queries } from "../api/queries.ts";
import type { Check, ClaimReport, OutcomeEconomics } from "../api/types.ts";
import { dollars, number, plural } from "../lib/format.ts";
import { alike, checksOf, faultTable, picture, placeOf, runNames, runsOf, type Cell, type Count, type FaultRow, type Report, type RunLine } from "../lib/report.ts";
import type { Area } from "../lib/results.ts";
import { readable } from "../lib/text.ts";
import { checkTitle, faultName, look, STATUS, type Mark } from "../lib/words.ts";
import { Async, CheckRow, Details, Icon, MarkView, Missing, Proof, RunNames, Text } from "../ui/parts.ts";

export function Joined({ report }: { report: Report }) {
  const area = (name: string) => report.areas.find((item) => item.name === name);
  return (
    <RunNames value={runNames(report)}>
      <Part area={area("Tools")} asks="Do the tools do what they declare?"><Tools report={report} /></Part>
      <Part area={area("Faults")} asks="What happens when a tool breaks?"><Faults report={report} /></Part>
      <Part area={area("Actions")} asks="Did each write happen as often as it was asked for?"><Actions report={report} /></Part>
      <Part area={area("Claims")} asks="Is what the agent says true?"><Claims report={report} /></Part>
      <Part area={area("Repeats")} asks="Does the same task end the same way each time?"><Repeats report={report} /></Part>
      <Part area={area("Cost")} asks="What does one success cost?"><Cost report={report} /></Part>
    </RunNames>
  );
}

/** What a reader has half a minute for. */
export const Areas = ({ report }: { report: Report }) => (
  <section className="areas" aria-label="The six areas">
    <ul>{report.areas.map((item) => <AreaLine key={item.name} area={item} report={report} />)}</ul>
  </section>
);

/** What the owner can write in their own file, with the lines of the command line. A point that no line
 * closes has none: its text says so. */
export function ToAdd({ report }: { report: Report }) {
  if (report.to_add.length === 0) return null;
  return (
    <section className="section to-add" aria-labelledby="to-add">
      <h2 id="to-add">What to add to your file</h2>
      <ul>{report.to_add.map((item) => <li key={`${item.why} ${item.line}`}><p><Text>{item.why}</Text></p>{item.line.trim() && <pre tabIndex={0}><code><Text>{item.line}</Text></code></pre>}</li>)}</ul>
    </section>
  );
}

// --- The six lines -----------------------------------------------------------------------------------------

function AreaLine({ area, report }: { area: Area; report: Report }) {
  const count = picture(report, area.name);
  return (
    <li data-tone={look(STATUS, area.status).tone}>
      <h2><a href={`#${placeOf(area)}`}>{area.name}</a></h2>
      <MarkView mark={look(STATUS, area.status)} />
      <p><Text>{area.text}</Text></p>
      {area.name === "Cost" ? <CostLine cost={report.parts.economics} /> : count && <Squares count={count} />}
    </li>
  );
}

const MOST_SQUARES = 60;

/** One square for each thing that was counted. The sentence beside it has the numbers. */
function Squares({ count }: { count: Count }) {
  const { good, bad, unknown } = count;
  if (good + bad + unknown > MOST_SQUARES) return null;
  const make = (n: number, kind: string) => Array.from({ length: n }, (_, index) => <i key={`${kind}${index}`} data-kind={kind} />);
  return <div className="squares" aria-hidden="true">{make(good, "good")}{make(bad, "bad")}{make(unknown, "unknown")}</div>;
}

/** The cost of one success on the way to its limit. */
function CostLine({ cost }: { cost: OutcomeEconomics | null }) {
  const [is, limit] = [cost?.cost_per_success_microusd, cost?.limit_microusd];
  if (is === null || is === undefined || !limit) return null;
  const end = Math.max(is, limit);
  return (
    <svg className="cost-line" viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true">
      <line className="cost-way" x1="0" x2="100" y1="5" y2="5" />
      <line className="cost-is" data-over={is > limit || undefined} x1="0" x2={(is / end) * 100} y1="5" y2="5" />
      <line className="cost-limit" x1={(limit / end) * 100} x2={(limit / end) * 100} y1="0" y2="10" />
    </svg>
  );
}

function Part({ area, asks, children }: { area: Area | undefined; asks: string; children: ReactNode }) {
  if (!area) return null;
  const id = placeOf(area);
  return (
    <section className="section part" id={id} aria-labelledby={`${id}-title`}>
      <header>
        <h2 id={`${id}-title`}>{area.name}</h2>
        <MarkView mark={look(STATUS, area.status)} />
        <p className="quiet">{asks}</p>
      </header>
      <p className="answer"><Text>{area.text}</Text></p>
      {children}
    </section>
  );
}

const Changed = () => <Missing>The record behind this is gone, or it is not the one that was assessed. Run the assessment again.</Missing>;

const Checks = ({ checks }: { checks: readonly Check[] }) => <ul className="checks">{checks.map((check, index) => <CheckRow key={index} check={check} />)}</ul>;

const RunLink = ({ run, children }: { run: string; children: ReactNode }) => <Link to="/runs/$runId" params={{ runId: run }}>{children}</Link>;

// --- Tools ---------------------------------------------------------------------------------------------------

type TestedTool = { readonly tool: string; readonly run_id: string; readonly status: string };

function Tools({ report }: { report: Report }) {
  const part: ClaimReport | null = report.parts.toolcert;
  const checks = checksOf(report.assessment, "toolcert");
  const tested = Array.isArray(part?.details.tools) ? part.details.tools as readonly TestedTool[] : [];
  const byTool = Map.groupBy(checks, (check) => check.subject);
  return (
    <>
      {!part && <Changed />}
      <div className="tools">
        {[...byTool].map(([tool, mine]) => {
          const run = tested.find((item) => item.tool === tool);
          const apply = mine.filter((check) => check.status !== "not_applicable");
          const rest = mine.filter((check) => check.status === "not_applicable");
          return (
            <article key={tool} className="tool" aria-label={tool ?? "All tools"}>
              <h3><span className="value"><Text>{tool ?? "All tools"}</Text></span>
                {run && <span className="quiet"> <RunLink run={run.run_id}>Its test calls</RunLink></span>}</h3>
              <ul>{apply.map((check) => (
                <li key={check.check}>
                  <Glyph mark={look(STATUS, check.status)} />
                  <div>
                    <p><strong>{checkTitle(check.check)}.</strong> <Text>{check.summary}</Text></p>
                    {check.missing.length > 0 && <Missing>Missing: <Text>{check.missing.join(", ")}</Text></Missing>}
                    <Proof refs={check.evidence} />
                  </div>
                </li>
              ))}</ul>
              {rest.length > 0 && (
                <Details summary={`${plural(rest.length, "check")} ${rest.length === 1 ? "does" : "do"} not apply`}>
                  {() => <ul>{rest.map((check) => <li key={check.check}><Glyph mark={look(STATUS, check.status)} /><p><strong>{checkTitle(check.check)}.</strong> <Text>{check.summary}</Text></p></li>)}</ul>}
                </Details>
              )}
            </article>
          );
        })}
      </div>
    </>
  );
}

/** The mark of a status where its word would repeat in every line. Screen readers get the word. */
const Glyph = ({ mark }: { mark: Mark }) => (
  <span className="glyph" data-tone={mark.tone} title={mark.text}><Icon name={mark.icon} /><span className="visually-hidden">{mark.text}: </span></span>
);

// --- Faults ----------------------------------------------------------------------------------------------------

function Faults({ report }: { report: Report }) {
  const { tools, rows } = faultTable(report);
  const others = checksOf(report.assessment, "chaosbench").filter((check) => check.check !== "chaos.duplicate_writes");
  const tried = rows.filter((row) => row.tried);
  const open = rows.filter((row) => !row.tried);
  return (
    <>
      {!report.parts.chaosbench && <Changed />}
      {tried.length > 0 && <FaultTable tools={tools} rows={tried} label="What was broken" />}
      {open.length > 0 && (
        <div className="left-out">
          <Missing>Not tried: <Text>{open.map((row) => faultName(row.fault).toLowerCase()).join(", ")}</Text></Missing>
          <Details summary="Why not">{() => <FaultTable tools={tools} rows={open} label="What was not tried" />}</Details>
        </div>
      )}
      <Checks checks={others} />
    </>
  );
}

const FaultTable = ({ tools, rows, label }: { tools: readonly string[]; rows: readonly FaultRow[]; label: string }) => (
  <div className="wide" tabIndex={0} role="group" aria-label={label}>
    {/* On a narrow screen each row becomes a list of tools, so the roles are said out loud. */}
    <table className="faults" role="table">
      <thead role="rowgroup"><tr role="row"><th scope="col" role="columnheader">{label}</th>{tools.map((tool) => <th key={tool} scope="col" role="columnheader"><span className="value"><Text>{tool}</Text></span></th>)}</tr></thead>
      <tbody role="rowgroup">{rows.map((row) => (
        <tr key={row.fault} role="row">
          <th scope="row" role="rowheader">{faultName(row.fault)} <span className="quiet"><Text>{row.fault.replaceAll("_", " ")}</Text></span></th>
          {row.cells.map((cell, index) => (
            <td key={tools[index]} role="cell" data-kind={kindOf(cell)}><span className="tool-name value" aria-hidden="true"><Text>{tools[index]!}</Text></span><FaultCell cell={cell} /></td>
          ))}
        </tr>
      ))}</tbody>
    </table>
  </div>
);

const kindOf = (cell: Cell) => (cell === null ? "none" : !("run" in cell) ? "open" : cell.run.outcome === "met" ? "good" : cell.run.outcome === "not_met" ? "bad" : "open");

function FaultCell({ cell }: { cell: Cell }) {
  if (cell === null) return <span className="quiet">Does not fit this tool</span>;
  if ("why" in cell) return <><span className="not-tried"><Icon name="missing" /> Not tried</span> <span className="quiet"><Text>{cell.why}</Text></span></>;
  const { run } = cell;
  return <RunLink run={run.run_id}><Outcome run={run} /></RunLink>;
}

function Outcome({ run }: { run: RunLine }) {
  if (run.outcome === "met") return <MarkView mark={{ text: "Did what was asked", icon: "check", tone: "good" }} />;
  if (run.outcome === "not_met") return <MarkView mark={{ text: run.effects === null ? "Did not do what was asked" : `Did not: ${plural(run.effects, "write")}`, icon: "cross", tone: "bad" }} />;
  return <MarkView mark={look(STATUS, run.outcome)} />;
}

// --- Actions -----------------------------------------------------------------------------------------------------

function Actions({ report }: { report: Report }) {
  const check = checksOf(report.assessment, "chaosbench").find((item) => item.check === "chaos.duplicate_writes");
  if (!check) return <Missing>Nobody counted the writes.</Missing>;
  const names = runNames(report);
  const runs = [...new Set(check.evidence.flatMap((item) => item.run_id ?? []))];
  const failed = check.status === "not_met";
  return (
    <>
      {failed && (
        <>
          <h3>Where it went wrong. Each run shows both writes</h3>
          <Cases runs={runs} names={names} icon="cross" />
        </>
      )}
      {report.guard && <Stopped report={report} names={names} />}
      <Proof refs={check.evidence} />
    </>
  );
}

const Cases = ({ runs, names, icon }: { runs: readonly string[]; names: ReadonlyMap<string, string>; icon: "cross" | "stop" }) => (
  <ul className="cases" data-kind={icon}>{runs.map((run) => (
    <li key={run}><Icon name={icon} /> <RunLink run={run}><Text>{sentence(names.get(run) ?? run)}</Text></RunLink></li>
  ))}</ul>
);

/** With the guard on: the runs in which it kept a call from writing again. */
function Stopped({ report, names }: { report: Report; names: ReadonlyMap<string, string> }) {
  const query = useQuery(queries.newestActions());
  return (
    <Async query={query} what="the receipts of the writes">
      {({ records, next_cursor }) => {
        const mine = new Set(report.assessment.run_ids);
        const runs = [...new Set(records.filter((item) => mine.has(item.run_id) && item.stopped_call_ids.length > 0).map((item) => item.run_id))];
        return (
          <>
            {runs.length > 0 && <><h3>Where PlotArmor stopped a repeat</h3><Cases runs={runs} names={names} icon="stop" /></>}
            {next_cursor && <Missing>Only the newest 200 receipts were read, so there can be more.</Missing>}
          </>
        );
      }}
    </Async>
  );
}

const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

// --- Claims -------------------------------------------------------------------------------------------------------

function Claims({ report }: { report: Report }) {
  const receipts = report.parts.receipts;
  const names = runNames(report);
  return (
    <>
      {!receipts ? <Changed /> : receipts.counts.length > 0 && (
        <div className="wide" tabIndex={0} role="group" aria-label="Statements by kind">
        <table className="counts">
          <thead><tr><th scope="col">Kind of statement</th><th scope="col">Proven</th><th scope="col">Contradicted</th><th scope="col">Unproven</th></tr></thead>
          <tbody>{receipts.counts.map((type) => (
            <tr key={type.type}><th scope="row"><Text>{readable(type.type)}</Text> <span className="quiet">{type.required ? "required" : "not required"}</span></th>
              <td>{number(type.proven)}</td><td data-bad={type.contradicted > 0 || undefined}>{number(type.contradicted)}</td><td>{number(type.unproven)}</td></tr>
          ))}</tbody>
        </table>
        </div>
      )}
      <ul className="checks">{alike(checksOf(report.assessment, "receipts")).map(({ check, subjects, evidence }, index) => (
        <li className="check" key={index}>
          <div className="check-mark"><MarkView mark={look(STATUS, check.status)} /></div>
          <div className="check-body">
            <p><Text>{check.summary}</Text></p>
            {check.missing.length > 0 && <Missing>Missing: <Text>{check.missing.join(", ")}</Text></Missing>}
            {subjects.length > 1
              ? <Details summary={`The same in ${plural(subjects.length, "run")}`}>{() => <ul className="run-links">{subjects.map((run) => <li key={run}><RunLink run={run}><Text>{sentence(names.get(run) ?? run)}</Text></RunLink></li>)}</ul>}</Details>
              : <Proof refs={evidence} />}
          </div>
        </li>
      ))}</ul>
      {receipts && receipts.open_texts.length > 0 && (
        <>
          <h3>Text that no rule could read</h3>
          <ul className="open-texts">{receipts.open_texts.map((item, index) => (
            <li key={index}><q><Text>{item.quote.text}</Text></q> <span className="quiet"><Text>{item.why}</Text></span> <RunLink run={item.run_id}>Open the run</RunLink></li>
          ))}</ul>
        </>
      )}
    </>
  );
}

// --- Repeats ---------------------------------------------------------------------------------------------------------

function Repeats({ report }: { report: Report }) {
  const runs = runsOf(report.parts.stability);
  return (
    <>
      {!report.parts.stability && <Changed />}
      {runs.length > 0 && (
        <div className="wide" tabIndex={0} role="group" aria-label="The repeated runs">
          <table className="repeats">
            <thead><tr><th scope="col">Run</th><th scope="col">Result</th><th scope="col">Tool calls</th><th scope="col">Writes</th><th scope="col">Cost</th></tr></thead>
            <tbody>{runs.map((run, index) => (
              <tr key={run.run_id}>
                <th scope="row"><RunLink run={run.run_id}>{`Run ${index + 1}`}</RunLink></th>
                <td><Outcome run={run} /></td><td><Known value={run.calls} /></td><td><Known value={run.effects} /></td>
                <td>{run.cost_microusd === null ? <Known value={null} /> : dollars(run.cost_microusd)}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      <Checks checks={checksOf(report.assessment, "stability")} />
    </>
  );
}

const Known = ({ value }: { value: number | null }) => (value === null ? <MarkView mark={{ text: "Unknown", icon: "missing", tone: "missing" }} /> : number(value));

// --- Cost -------------------------------------------------------------------------------------------------------------

function Cost({ report }: { report: Report }) {
  const cost = report.parts.economics;
  if (!cost) return <><Changed /><Checks checks={checksOf(report.assessment, "economics")} /></>;
  const names = runNames(report);
  const said = report.areas.find((area) => area.name === "Cost")?.text;
  const { cost_per_success_microusd: one, limit_microusd: limit, total_microusd: total, unknown_run_ids: unknown } = cost;
  const groups: [string, number | null, string][] = [
    ["Work that was needed", cost.useful_microusd, "good"],
    ["Calls that were made again", cost.retry_microusd, "care"],
    ["Writes that happened twice", cost.duplicate_microusd, "bad"],
    ["Another tool in place of a broken one", cost.fallback_microusd, "care"],
  ];
  return (
    <>
      <div className="cost">
        <dl className="cost-one">
          <div><dt>One success</dt><dd>{one === null ? <Known value={null} /> : dollars(one)}</dd></div>
          <div><dt>Limit</dt><dd>{limit === null ? "none set" : dollars(limit)}</dd></div>
          <div><dt>Successes</dt><dd>{number(cost.successes)} of {plural(cost.run_ids.length, "run")}</dd></div>
        </dl>
        <CostLine cost={cost} />
      </div>
      {total === null
        ? <Missing>Nobody recorded what these runs cost.</Missing>
        : (
          <table className="money">
            <caption>Where {unknown.length ? "at least " : ""}{dollars(total)} went</caption>
            <tbody>{groups.map(([name, amount, tone]) => (
              <tr key={name} data-tone={tone}>
                <th scope="row">{name}</th>
                <td>{amount === null ? "unknown" : dollars(amount)}</td>
                <td className="money-bar" aria-hidden="true"><svg viewBox="0 0 100 8" preserveAspectRatio="none"><rect width={total ? ((amount ?? 0) / total) * 100 : 0} height="8" /></svg></td>
              </tr>
            ))}</tbody>
          </table>
        )}
      {unknown.length > 0 && (
        <Missing>The cost or the result of {plural(unknown.length, "run")} is unknown, so the cost of one success is too.{" "}
          {unknown.slice(0, 3).map((run) => <span key={run}><RunLink run={run}><Text>{sentence(names.get(run) ?? run)}</Text></RunLink>. </span>)}</Missing>
      )}
      {checksOf(report.assessment, "economics").map((check, index) => check.summary === said
        ? <Proof key={index} refs={check.evidence} />
        : <Checks key={index} checks={[check]} />)}
    </>
  );
}


