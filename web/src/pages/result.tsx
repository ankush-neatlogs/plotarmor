// One page for a result: the certificate or baseline that came from it, or a report when there is none.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link } from "@tanstack/react-router";
import { isUnreadable } from "../api/client.ts";
import { queries } from "../api/queries.ts";
import type { Assessment, Certificate, ClaimResult, Verification } from "../api/types.ts";
import { date, dateTime, money, number, plural } from "../lib/format.ts";
import type { Report } from "../lib/report.ts";
import { areas, cause, certificateMark, isGuarded, isOpen, limitsOf, openChecks, verdictMark, type Area } from "../lib/results.ts";
import { readable, shortIds } from "../lib/text.ts";
import { checkTitle, CLAIM, look, STATUS, type Mark } from "../lib/words.ts";
import { useHash } from "../ui/hash.ts";
import { Async, CheckRow, Details, Empty, Fact, Facts, Icon, Loading, MarkView, Missing, Problem, Text, Time, useTitle, Value } from "../ui/parts.ts";
import { Areas, Joined, ToAdd } from "./report.tsx";

const certificateRoute = getRouteApi("/certificates/$certificateId");
const resultRoute = getRouteApi("/results/$resultId");
const claimRoute = getRouteApi("/results/$resultId/$claim");

export function CertificatePage() {
  const { certificateId } = certificateRoute.useParams();
  const query = useQuery(queries.certificate(certificateId));
  const verification = useQuery(queries.verify(certificateId));
  return (
    <Async query={query} what="this certificate" whole>
      {({ certificate, signed }) => (
        <ResultView assessment={certificate.assessment} certificate={certificate} verification={verification.data} failure={verification.error?.message}
          checking={verification.isPending} signed={{ key: signed.key_id, algorithm: signed.algorithm }} />
      )}
    </Async>
  );
}

export function ResultPage() {
  const { resultId } = resultRoute.useParams();
  const query = useQuery(queries.assessment(resultId));
  const certificates = useQuery(queries.certificates());
  const certificate = certificates.data?.records.filter((item): item is Certificate => !isUnreadable(item)).find((item) => item.assessment.assessment_id === resultId);
  const verification = useQuery({ ...queries.verify(certificate?.certificate_id ?? ""), enabled: certificate !== undefined });
  return (
    <Async query={query} what="this result" whole>
      {(assessment) => <>
        {certificates.isError && <Problem error={certificates.error} what="the certificates" again={() => void certificates.refetch()} />}
        {certificates.data?.records.some(isUnreadable) && <UnreadableList items={certificates.data.records.filter(isUnreadable)} />}
        <ResultView assessment={assessment} certificate={certificate ?? null} verification={verification.data} failure={verification.error?.message} checking={verification.isPending && certificate !== undefined} signed={null} />
      </>}
    </Async>
  );
}

function UnreadableList({ items }: { items: readonly { readonly file: string; readonly message: string }[] }) {
  return <ul className="results unreadable-list">{items.map((item) => <li key={item.file}><MarkView mark={{ text: "Could not be read", icon: "missing", tone: "missing" }} /><div><Text>{item.file}</Text><p><Text>{item.message}</Text></p></div></li>)}</ul>;
}
type Signed = { readonly key: string; readonly algorithm: string } | null;

type View = {
  readonly assessment: Assessment; readonly certificate: Certificate | null; readonly verification: Verification | undefined;
  readonly checking: boolean; readonly signed: Signed;
  readonly failure: string | undefined; // why the certificate could not be verified at all
};

/** A result before release comes with a joined report, which was worked out again from the stored records. */
function ResultView(view: View) {
  const query = useQuery({ ...queries.report(view.assessment.assessment_id), enabled: view.assessment.plane === "build" });
  if (query.isLoading) return <Loading what="the report" />;
  return (
    <>
      {query.isError && <Problem error={query.error} what="the joined report" again={() => void query.refetch()} />}
      <Result {...view} report={query.data ?? null} />
    </>
  );
}

function Result({ report, verification, checking, signed, failure, ...view }: View & { report: Report | null }) {
  const assessment = report?.assessment ?? view.assessment;
  // Records that were changed later no longer support a certificate, whatever its signature says.
  const undone = view.certificate !== null && report !== null && report.certificate === null;
  const certificate = undone ? null : view.certificate;
  const { agent, plane } = assessment;
  const now = Date.now();
  const mark: Mark = certificate
    ? checking && certificate.kind === "certificate" ? { text: "Checking the signature", icon: "clock", tone: "missing" } : certificateMark(certificate, verification, now)
    : verdictMark(assessment);
  useTitle(`${mark.text}: ${agent.name} ${agent.version}`);
  const open = openChecks(assessment);
  const lines = areas(assessment);
  useHash(report !== null);
  const taken = verification?.revocation;
  return (
    <article>
      <header className="verdict" data-tone={mark.tone}>
        <p className="over"><Text>{agent.name}</Text>, version <span className="version"><Text>{agent.version}</Text></span> · {plane === "build" ? "tested before release" : "in production"}{report && <> · {report.verdict}</>}</p>
        <h1><MarkView mark={mark} large /></h1>
        <p className="lead">{taken ? <>Taken back on {date(taken.at_ms)}: <Text>{taken.reason}</Text></> : report ? <><strong><Text>{report.title}</Text></strong> <Text>{report.reason}</Text></> : <Text>{cause(assessment)}</Text>}</p>
        <p className="quiet">{explain(assessment, certificate, mark, { undone, unsigned: report?.certificate?.signed === false ? report.certificate : null, reason: verification?.reason ?? failure, notChecked: verification?.state === "not_checked" })}
          {isGuarded(assessment) && " It is about the agent with PlotArmor's guard switched on."}
          {report && <><br />Mode: {report.mode ?? (report.guard ? "guard" : "observe")} ({report.mode_source ?? "not recorded"})</>}
        </p>
        {certificate && verification?.state === "not_checked" && <p className="next"><Icon name="arrow" /> <span><Text>{verification.reason}</Text></span></p>}
        {report?.next && <p className="next"><Icon name="arrow" /> <span><Text>{report.next}</Text></span></p>}
      </header>

      {report && <Areas report={report} />}
      {report && <ToAdd report={report} />}
      {certificate && mark.tone !== "missing" && verification?.state !== "not_checked" && <Validity certificate={certificate} verification={verification} now={now} />}
      {report && <Joined report={report} />}
      {certificate && <SinceThen certificate={certificate} />}

      {!report && open.length > 0 && (
        <section className="section" aria-labelledby="why">
          <h2 id="why">{assessment.verdict === "BLOCK" ? "What stands in the way" : "What keeps it from a pass"}</h2>
          <ul className="checks">{open.map(({ check }, index) => <CheckRow key={index} check={check} />)}</ul>
        </section>
      )}

      {!report && <section className="section" aria-labelledby="claims">
        <h2 id="claims">{lines.length > 0 ? "What was checked" : "Claims"}</h2>
        <ul className="claims">{lines.length > 0
          ? lines.map((area) => <AreaRow key={area.name} area={area} result={assessment.assessment_id} />)
          : assessment.claims.map((claim) => <ClaimRow key={claim.claim} claim={claim} result={assessment.assessment_id} />)}</ul>
      </section>}

      <Covers assessment={assessment} certificate={certificate} signed={signed} directory={report?.directory} />
    </article>
  );
}

type State = { readonly undone: boolean; readonly unsigned: Report["certificate"]; readonly reason: string | undefined; readonly notChecked: boolean };

function explain(assessment: Assessment, certificate: Certificate | null, mark: Mark, { undone, unsigned, reason, notChecked }: State): string {
  if (undone) return "There is a certificate, but records behind it were changed or are gone. It proves nothing now.";
  if (notChecked && certificate) return `Do not rely on this ${certificate.kind} yet.${unsigned ? " The evidence below is whole: it was checked again just now." : ""}`;
  if (unsigned && assessment.verdict === "PASS") return `${(unsigned.state && unsigned.reason) || "Nobody signed this result."} So it is not a certificate that others can rely on.`;
  if (assessment.plane === "production") return "This compares production with the certificate. It does not certify a version.";
  if (mark.text === "Not verified") return `${reason ?? "Nobody could check the certificate."} Do not rely on it yet.`;
  if (mark.text === "Certified") return "This covers the version, tools and faults below, in the runs that were recorded. It says nothing about other versions.";
  if (certificate?.kind === "baseline") return "Every required claim was met, but not all. Production can be compared with this result. It is not a certificate.";
  if (assessment.verdict === "BLOCK") return "This is a report. No certificate was issued for this version.";
  if (certificate) return "Test the version again to get a new certificate.";
  return "No certificate is on record for this result.";
}

/** From issue to expiry, and where now is. The line ends where the certificate was taken back. */
function Validity({ certificate, verification, now }: { certificate: Certificate; verification: Verification | undefined; now: number }) {
  const { issued_at_ms: from, expires_at_ms: to } = certificate;
  const end = verification?.revocation?.at_ms ?? to;
  const share = (at: number) => Math.min(100, Math.max(0, ((at - from) / (to - from)) * 100));
  const over = now >= end;
  return (
    <section className="validity" aria-label="How long it is valid">
      <svg className="validity-line" viewBox="0 0 100 4" preserveAspectRatio="none" aria-hidden="true">
        <line className="validity-all" x1="0" x2="100" y1="2" y2="2" />
        <line className="validity-past" x1="0" x2={share(Math.min(now, end))} y1="2" y2="2" />
      </svg>
      <dl>
        <div><dt>Issued</dt><dd>{date(from)}</dd></div>
        <div><dt>{verification?.revocation ? "Taken back" : over ? "Ended" : "Left"}</dt>
          <dd>{verification?.revocation ? date(end) : over ? date(to) : plural(Math.ceil((to - now) / 86_400_000), "day")}</dd></div>
        <div><dt>{certificate.kind === "baseline" ? "Use it until" : "Expires"}</dt><dd>{date(to)}</dd></div>
      </dl>
    </section>
  );
}

/** One of the six lines that `plotarmor assess` prints, word for word. */
function AreaRow({ area, result }: { area: Area; result: string }) {
  return (
    <li>
      <MarkView mark={look(STATUS, area.status)} />
      <div>
        <h3><Link to="/results/$resultId/$claim" params={{ resultId: result, claim: area.claim }}>{area.name}</Link></h3>
        <p><Text>{area.text}</Text></p>
      </div>
    </li>
  );
}

function ClaimRow({ claim, result }: { claim: ClaimResult; result: string }) {
  const words = CLAIM[claim.claim] ?? { name: readable(claim.claim), says: readable(claim.claim), about: "" };
  const applies = claim.checks.filter((check) => check.status !== "not_applicable");
  const met = applies.filter((check) => check.status === "met").length;
  return (
    <li>
      <MarkView mark={look(STATUS, claim.status)} />
      <div>
        <h3><Link to="/results/$resultId/$claim" params={{ resultId: result, claim: claim.claim }}>{words.says}</Link></h3>
        <p className="quiet">{words.name}. {applies.length === 0 ? "Nothing was checked." : `${met} of ${plural(applies.length, "check")} met.`}{claim.claim === "economics" && " It is not required for a certificate."}</p>
      </div>
    </li>
  );
}

/** What the newest drift report says has changed since the certificate. */
function SinceThen({ certificate }: { certificate: Certificate }) {
  const query = useQuery(queries.drift(certificate.certificate_id));
  const results = useQuery(queries.assessments());
  const live = results.data?.records.filter((item): item is Assessment => !isUnreadable(item)).find((item) => item.baseline_id === certificate.certificate_id);
  return (
    <section className="section" aria-labelledby="since">
      <h2 id="since">Since then</h2>
      <Async query={query} what="the comparison with production">
        {({ records: [report] }) => {
          if (!report) return <Missing>Production was not compared with this {certificate.kind} yet.</Missing>;
          const changed = report.checks.filter((check) => check.status === "not_met");
          const unknown = report.checks.filter((check) => isOpen(check.status) && check.status !== "not_met");
          return (
            <>
              <p className="since">{changed.length ? `Changed in production: ${changed.map((check) => checkTitle(check.check).toLowerCase()).join(", ")}.` : "Production runs what this result covers."}
                {unknown.length > 0 && ` ${plural(unknown.length, "part")} could not be compared.`}{" "}
                <span className="quiet">{date(report.window.from_ms)} to {date(report.window.to_ms)}</span>
                {live && <><br /><Link to="/results/$resultId" params={{ resultId: live.assessment_id }}>Newest production result</Link> <MarkView mark={verdictMark(live)} /></>}
                <br /><Link to="/certificates/$certificateId/drift" params={{ certificateId: certificate.certificate_id }}>Open the full drift report</Link>
              </p>
              {changed.length + unknown.length > 0 && <ul className="checks">{[...changed, ...unknown].map((check, index) => <CheckRow key={index} check={check} />)}</ul>}
            </>
          );
        }}
      </Async>
    </section>
  );
}

function Covers({ assessment, certificate, signed, directory }: { assessment: Assessment; certificate: Certificate | null; signed: Signed; directory: string | undefined }) {
  const { agent, coverage, window } = assessment;
  return (
    <section className="section" aria-labelledby="covers">
      <h2 id="covers">What this covers</h2>
      <Facts>
        <Fact name="Agent"><Text>{agent.name}</Text> <span className="value"><Text>{agent.version}</Text></span></Fact>
        <Fact name="Model">{agent.model ? <Value value={agent.model} /> : <Missing>Not reported</Missing>}</Fact>
        <Fact name="Tools"><span className="pairs">{assessment.tools.map((tool) => <span className="pair" key={tool.name}><Value value={tool.name} /> <span className="quiet">version <Text>{tool.version}</Text></span></span>)}</span></Fact>
        {window && <Fact name="From and to">{dateTime(window.from_ms)} to {dateTime(window.to_ms)}</Fact>}
        {coverage && <Fact name="Runs in this time">{coverage.total_runs === null ? <Missing>Nobody counted all runs</Missing> : `${number(coverage.covered_runs)} of ${number(coverage.total_runs)} are on record`}</Fact>}
        {coverage && <Fact name="Statements checked in">{plural(coverage.sampled_runs, "run")} of {number(coverage.covered_runs)}: <Text>{coverage.sampling_rule}</Text></Fact>}
        <Fact name="Made on"><Time at={assessment.created_at_ms} /></Fact>
        {directory && <Fact name="All records are in"><Value value={directory} /></Fact>}
        {assessment.baseline_id && <Fact name="Compared with"><Link to="/certificates/$certificateId" params={{ certificateId: assessment.baseline_id }}><Text>{assessment.baseline_id}</Text></Link></Fact>}
      </Facts>
      <Details summary={`Limits set by the owner (${Object.keys(limitsOf(assessment)).length})`}>
        {() => <Facts>{Object.entries(limitsOf(assessment)).map(([name, value]) => <Fact key={name} name={readable(name.replace(/_microusd$/, ""))}>{name.endsWith("_microusd") && typeof value === "number" ? money(value) : <Value value={value} />}</Fact>)}</Facts>}
      </Details>
      <Details summary={`Runs (${assessment.run_ids.length})`}>
        {() => <ul className="run-links">{assessment.run_ids.map((run) => <li key={run}><Link to="/runs/$runId" params={{ runId: run }}><Text>{shortIds(run)}</Text></Link></li>)}</ul>}
      </Details>
      <Details summary="Hashes and signature">
        {() => (
          <Facts>
            <Fact name="Result"><Value value={assessment.assessment_id} /></Fact>
            {certificate && <Fact name={readable(certificate.kind)}><Value value={certificate.certificate_id} /></Fact>}
            {signed && <Fact name="Signed with"><Value value={signed.key} /> <span className="quiet">{signed.algorithm}</span></Fact>}
            <Fact name="Rules"><Value value={assessment.rules_version} /></Fact>
            <Fact name="Prompt">{agent.prompt_sha256 ? <Value value={agent.prompt_sha256} /> : <Missing>Not reported</Missing>}</Fact>
            <Fact name="Configuration">{agent.config_sha256 ? <Value value={agent.config_sha256} /> : <Missing>Not reported</Missing>}</Fact>
            {assessment.tools.map((tool) => <Fact key={tool.name} name={tool.name}><Value value={tool.definition_sha256} /></Fact>)}
          </Facts>
        )}
      </Details>
    </section>
  );
}

/** Every check of one claim, for each of them: ToolCert, ChaosBench, Stability, Receipts, Economics, Drift. */
export function ClaimPage() {
  const { resultId, claim: name } = claimRoute.useParams();
  const query = useQuery(queries.assessment(resultId));
  const words = Object.hasOwn(CLAIM, name) ? CLAIM[name as ClaimResult["claim"]] : null;
  useTitle(words?.name ?? readable(name));
  return (
    <Async query={query} what="this result" whole>
      {(assessment) => {
        const claim = assessment.claims.find((item) => item.claim === name);
        const back = <Link to="/results/$resultId" params={{ resultId }}>Result of <Text>{assessment.agent.name}</Text>, version <Text>{assessment.agent.version}</Text></Link>;
        if (!claim || !words) return <Empty title="This result has no such claim" whole><p>{back}</p></Empty>;
        const bySubject = Map.groupBy(claim.checks, (check) => (name === "toolcert" ? check.subject : null));
        return (
          <article>
            <header className="page-head">
              <p className="over">{back} · {words.name}</p>
              <h1>{words.asks}</h1>
              <p><MarkView mark={look(STATUS, claim.status)} /></p>
              <p className="lead">{words.about}</p>
            </header>
            {claim.checks.length === 0 && <Missing>Nothing was checked, so this claim has no evidence.</Missing>}
            {[...bySubject].map(([subject, checks]) => (
              <section className="section" key={subject ?? ""} aria-label={subject ?? "Checks"}>
                {subject && <h2><Text>{readable(subject)}</Text></h2>}
                <ul className="checks">{checks.map((check, index) => <CheckRow key={index} check={subject ? { ...check, subject: null } : check} />)}</ul>
              </section>
            ))}
          </article>
        );
      }}
    </Async>
  );
}
