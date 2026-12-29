import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { isUnreadable } from "../api/client.ts";
import { queries } from "../api/queries.ts";
import type { Assessment, Certificate, Passport, Verification } from "../api/types.ts";
import { date, plural } from "../lib/format.ts";
import { agentStates, byNeed, cause, certificateMark, needOf, summary, verdictMark, type AgentState } from "../lib/results.ts";
import { Async, Empty, Loading, MarkView, Missing, Problem, Text, useTitle } from "../ui/parts.ts";

/** The newest runs are read too, so that an agent without any result is on the page. */
const RUNS = 100;

export function AgentsPage() {
  useTitle("Agents");
  const assessments = useQuery(queries.assessments());
  const certificates = useQuery(queries.certificates());
  const passports = useQuery(queries.passports({}, undefined, RUNS));
  const now = Date.now();
  return (
    <>
      <header className="page-head"><h1>Agents</h1></header>
      <Async query={assessments} what="the results">
        {(results) => {
          if (certificates.isPending || passports.isPending) return <Loading what="the certificates and runs" />;
          const damaged = [
            ...results.records.filter(isUnreadable),
            ...(certificates.data?.records.filter(isUnreadable) ?? []),
            ...(passports.data?.records.filter(isUnreadable) ?? []),
          ];
          const resultRecords = results.records.filter((item): item is Assessment => !isUnreadable(item));
          const certificateRecords = certificates.data?.records.filter((item): item is Certificate => !isUnreadable(item)) ?? [];
          const passportRecords = passports.data?.records.filter((item): item is Passport => !isUnreadable(item)) ?? [];
          const states = agentStates(resultRecords, certificateRecords, passportRecords);
          const cut = results.next_cursor ?? certificates.data?.next_cursor;
          return (
            <>
              {certificates.isError && <Problem error={certificates.error} what="the certificates" again={() => void certificates.refetch()} />}
              {passports.isError && <Problem error={passports.error} what="the newest runs" again={() => void passports.refetch()} />}
              {damaged.length > 0 && <UnreadableList items={damaged} />}
              {states.length === 0
                ? <Empty title="No agent has reported yet"><p>Wrap the tools of an agent with PlotArmor and run it once. It appears here with its first run.</p><p><code>plotarmor assess FILE</code> tests your agent. The page docs/assess.md shows how. To see one that is ready, run <code>plotarmor demo --serve</code>.</p></Empty>
                : <AgentList states={states} noCertificates={certificates.isError} now={now} />}
              {cut && <Missing>This page uses the newest 200 results and certificates. Older ones are not counted here.</Missing>}
            </>
          );
        }}
      </Async>
    </>
  );
}

function UnreadableList({ items }: { items: readonly { readonly file: string; readonly message: string }[] }) {
  return <ul className="results unreadable-list">{items.map((item) => <li key={item.file}><MarkView mark={{ text: "Could not be read", icon: "missing", tone: "missing" }} /><div><Text>{item.file}</Text><p><Text>{item.message}</Text></p></div></li>)}</ul>;
}

function AgentList({ states, noCertificates, now }: { states: readonly AgentState[]; noCertificates: boolean; now: number }) {
  const checked = states.flatMap((state) => (state.certificate ? [state.certificate.certificate_id] : []));
  const answers = useQueries({ queries: checked.map((id) => queries.verify(id)) });
  const verification = new Map<string, Verification | undefined>(checked.map((id, index) => [id, answers[index]?.data]));
  const checking = answers.some((answer) => answer.isPending);
  const rows = states
    .map((state) => ({ state, need: needOf(state, state.certificate ? verification.get(state.certificate.certificate_id) : undefined, now) }))
    .sort((a, b) => byNeed(a.need, b.need));
  // The order depends on the certificates, so it would change under the reader if it came first.
  if (checking) return <Loading what="the certificates" />;
  return (
    <>
    <p className="lead agents-lead">{summary(rows.map((row) => row.need))}</p>
    <ul className="agents">
      {rows.map(({ state }) => (
        <li key={state.name} className="agent">
          <div className="agent-name">
            <h2><Text>{state.name}</Text></h2>
            <Link to="/runs" search={{ agent: state.name }}>Runs</Link>
          </div>
          <div className="agent-line">
            <Step name="Newest test" to={state.build} joined={joined(state, 0)}>{state.build && <p>{cause(state.build)}</p>}</Step>
            <div className="step" data-tone={state.certificate ? certificateMark(state.certificate, verification.get(state.certificate.certificate_id), now).tone : "missing"} data-joined={joined(state, 1)}>
              <h3>Certificate</h3>
              {state.certificate
                ? <Certified certificate={state.certificate} verification={verification.get(state.certificate.certificate_id)} now={now} />
                : noCertificates ? <Missing>Could not be read</Missing> : <Missing>None. No version was certified</Missing>}
            </div>
            <Step name="In production" to={state.production} joined={false}>
              {state.production && <><p>{cause(state.production)}</p>
                {state.production.window && <p className="quiet">{date(state.production.window.from_ms)} to {date(state.production.window.to_ms)}</p>}</>}
            </Step>
          </div>
        </li>
      ))}
    </ul>
    </>
  );
}

const versionsOf = ({ build, certificate, production }: AgentState) => [build?.agent.version, certificate?.assessment.agent.version, production?.agent.version];

/** The line goes on where the next step is about the same version, and is broken where it is not. */
const joined = (state: AgentState, step: 0 | 1) => {
  const versions = versionsOf(state);
  return versions[step] !== undefined && versions[step] === versions[step + 1];
};

function Step({ name, to, joined, children }: { name: string; to: Assessment | null; joined: boolean; children: React.ReactNode }) {
  return (
    <div className="step" data-tone={to ? verdictMark(to).tone : "missing"} data-joined={joined}>
      <h3>{name}</h3>
      {to
        ? <>
            <p><Link className="step-link" to="/results/$resultId" params={{ resultId: to.assessment_id }}><span className="version">Version <Text>{to.agent.version}</Text></span> <MarkView mark={verdictMark(to)} /></Link></p>
            {children}
          </>
        : <Missing>{name === "In production" ? "No production result" : "Never tested"}</Missing>}
    </div>
  );
}

function Certified({ certificate, verification, now }: { certificate: NonNullable<AgentState["certificate"]>; verification: Verification | undefined; now: number }) {
  const mark = certificateMark(certificate, verification, now);
  const left = Math.ceil((certificate.expires_at_ms - now) / 86_400_000);
  return (
    <>
      <p><Link className="step-link" to="/certificates/$certificateId" params={{ certificateId: certificate.certificate_id }}>
        <span className="version">Version <Text>{certificate.assessment.agent.version}</Text></span> <MarkView mark={mark} /></Link></p>
      <p>{verification?.revocation ? <Text>{verification.revocation.reason}</Text>
        : mark.tone === "missing" ? <Text>{verification?.reason ?? "Nobody could check it."}</Text>
        : certificate.kind === "baseline" ? "A baseline to compare with. It is not a certificate."
        : left > 0 ? `Valid until ${date(certificate.expires_at_ms)}, ${plural(left, "more day")}.` : `Ended on ${date(certificate.expires_at_ms)}.`}</p>
    </>
  );
}
