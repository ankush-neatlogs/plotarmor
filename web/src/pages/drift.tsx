import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link } from "@tanstack/react-router";
import { queries } from "../api/queries.ts";
import type { Certificate, DriftReport } from "../api/types.ts";
import { dateTime, number } from "../lib/format.ts";
import { driftHeadline, driftSummary } from "../lib/drift.ts";
import { readable, shortIds } from "../lib/text.ts";
import { Async, CheckRow, Details, Fact, Facts, Empty, Text, useTitle, Value } from "../ui/parts.ts";

const route = getRouteApi("/certificates/$certificateId/drift");

export function DriftPage() {
  const { certificateId } = route.useParams();
  const { report: selectedReport } = route.useSearch();
  const certificate = useQuery(queries.certificate(certificateId));
  const drift = useQuery(queries.drift(certificateId));
  return (
    <Async query={certificate} what="the certificate" whole>
      {({ certificate: signed }) => (
        <Async query={drift} what="the drift report" whole>
          {({ records }) => {
            const report = records.find((item) => item.report_id === selectedReport) ?? records[0];
            return report
              ? <DriftView certificate={signed} report={report} earlier={selectedReport ? [] : records.slice(1)} />
              : <Empty title="No drift report" whole><p>No production comparison is on record for this certificate.</p><p><Link to="/certificates/$certificateId" params={{ certificateId }}>Return to the certificate</Link></p></Empty>;
          }}
        </Async>
      )}
    </Async>
  );
}

function DriftView({ certificate, report, earlier }: { certificate: Certificate; report: DriftReport; earlier: readonly DriftReport[] }) {
  const { changed, unknown } = driftSummary(report);
  const tools = Array.isArray(certificate.assessment.tools) ? certificate.assessment.tools : [];
  const behaviors = Array.isArray(certificate.behaviors) ? certificate.behaviors : [];
  const checks: readonly DriftReport["checks"][number][] = Array.isArray(report.checks) ? report.checks : [];
  const runIds = Array.isArray(report.run_ids) && report.run_ids.length > 0
    ? report.run_ids
    : [...new Set(checks.flatMap((check) => check.evidence.map((evidence) => evidence.run_id).filter((runId): runId is string => runId !== null)))];
  useTitle(`Drift: ${certificate.assessment.agent.name} ${certificate.assessment.agent.version}`);
  return (
    <article>
      <header className="drift-head">
        <p className="over"><Link to="/certificates/$certificateId" params={{ certificateId: certificate.certificate_id }}>Certificate</Link> · <Text>{certificate.certificate_id}</Text></p>
        <h1>Drift from the certified version</h1>
        <p className="lead">{driftHeadline(report)} <Text>{report.running.name}</Text> ran from {dateTime(report.window.from_ms)} to {dateTime(report.window.to_ms)}.</p>
        <p className="quiet">The report uses the same stored checks as <Text>plotarmor drift</Text>. It does not make a new decision.</p>
        {typeof report.created_at_ms === "number" && <p className="quiet">Report made {dateTime(report.created_at_ms)}</p>}
        {earlier.length > 0 && <p className="earlier-reports">{earlier.length} earlier {earlier.length === 1 ? "report" : "reports"}: {earlier.map((item, index) => <span key={item.report_id}>{index > 0 && ", "}<Link to="/certificates/$certificateId/drift" params={{ certificateId: certificate.certificate_id }} search={{ report: item.report_id }}><Text>{item.report_id}</Text></Link></span>)}</p>}
      </header>

      <section className="section" aria-labelledby="certified">
        <h2 id="certified">What was certified</h2>
        <Facts>
          <Fact name="Agent"><Text>{certificate.assessment.agent.name}</Text> <span className="value"><Text>{certificate.assessment.agent.version}</Text></span></Fact>
          <Fact name="Model">{certificate.assessment.agent.model ? <Value value={certificate.assessment.agent.model} /> : "Not reported"}</Fact>
          <Fact name="Provider">{certificate.assessment.agent.provider ? <Value value={certificate.assessment.agent.provider} /> : "Not reported"}</Fact>
          <Fact name="Tools"><span className="pairs">{tools.map((tool) => <span className="pair" key={tool.name}><Value value={tool.name} /> <span className="quiet">version <Text>{tool.version}</Text></span></span>)}</span></Fact>
          <Fact name="Behavior">{behaviors.length ? behaviors.map((behavior) => <span className="pair" key={behavior.name}><Text>{readable(behavior.name)}</Text> <span className="quiet">at {behavior.measured}</span></span>) : "None recorded"}</Fact>
        </Facts>
      </section>

      <section className="section" aria-labelledby="ran">
        <h2 id="ran">What ran</h2>
        <Facts>
          <Fact name="Agent"><Text>{report.running.name}</Text> <span className="value"><Text>{report.running.version}</Text></span></Fact>
          <Fact name="Model">{report.running.model ? <Value value={report.running.model} /> : "Not reported"}</Fact>
          <Fact name="Provider">{report.running.provider ? <Value value={report.running.provider} /> : "Not reported"}</Fact>
          <Fact name="Time">{dateTime(report.window.from_ms)} to {dateTime(report.window.to_ms)}</Fact>
          <Fact name="Runs">{number(runIds.length)}</Fact>
        </Facts>
        <Details summary={`Runs in this report (${runIds.length})`}>
          {() => <ul className="run-links">{runIds.map((runId) => <li key={runId}><Link to="/runs/$runId" params={{ runId }}><Text>{shortIds(runId)}</Text></Link></li>)}</ul>}
        </Details>
      </section>

      <section className="section" aria-labelledby="differs">
        <h2 id="differs">What differs</h2>
        <p className="quiet">{changed.length ? `${changed.length === 1 ? "One check shows" : `${changed.length} checks show`} a difference.` : "No checked part differs."}{unknown.length ? ` ${unknown.length === 1 ? "One part cannot" : `${unknown.length} parts cannot`} be compared.` : ""}</p>
        <ul className="checks"><>{checks.map((check, index) => <CheckRow key={`${check.check}-${check.subject ?? index}`} check={check} />)}</></ul>
      </section>

      <section className="section" aria-labelledby="follows">
        <h2 id="follows">What follows</h2>
        <p className="answer">{changed.length > 0
          ? "The running agent differs from the certified record. Release the certified version again, or certify the changed version before use."
          : unknown.length > 0
            ? "The report lacks evidence for every comparison. Collect the missing evidence before relying on this result."
            : "No action follows from this report. The running agent matches the certified record for the checked parts."}</p>
        <p className="quiet"><Link to="/certificates/$certificateId" params={{ certificateId: certificate.certificate_id }}>Return to the certificate</Link></p>
      </section>
    </article>
  );
}
