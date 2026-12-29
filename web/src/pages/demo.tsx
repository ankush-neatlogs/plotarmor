// The page of `plotarmor demo`: the same request three times, side by side. A refund in the ledger is a
// solid block, so one or two is seen before a word is read. The evidence is one click away, in the run.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { queries } from "../api/queries.ts";
import { amountOf, because, counted, headline, stopped, type Demo, type DemoRun } from "../lib/demo.ts";
import { look, VERDICT } from "../lib/words.ts";
import { Async, Missing, MarkView, Text, useTitle } from "../ui/parts.ts";

const ABOUT: Record<DemoRun["subject"], string> = {
  raw: "The agent calls the payment system directly.",
  observe: "PlotArmor records every call. It stops nothing.",
  guard: "PlotArmor also stops a repeated refund.",
};

export function DemoPage() {
  useTitle("Demo");
  return <Async query={useQuery(queries.demo())} what="the demo" whole>{(demo) => <Story demo={demo} />}</Async>;
}

function Story({ demo }: { demo: Demo }) {
  const { proof, before_release: before } = demo;
  return (
    <>
      <header className="demo-head">
        <h1>{headline(demo)}</h1>
        <p className="lead"><q><Text>{demo.scenario.task}</Text></q> <Text>{demo.scenario.story.join(" ")}</Text></p>
        <p className="quiet">The same agent, the same request and the same lost answer, three times. The agent follows a script, and the payment system is made up.</p>
      </header>

      <div className="demo-runs">{demo.runs.map((run) => <Side key={run.subject} run={run} />)}</div>

      <section className="section" aria-labelledby="before">
        <h2 id="before">Before a release</h2>
        {before
          ? <div className="demo-before">
              <MarkView mark={look(VERDICT, before.verdict)} />
              <div>
                <p><strong><Text>{before.title}</Text></strong> <Text>{before.reason}</Text></p>
                <p className="quiet">PlotArmor ran this agent many times without the guard, and broke its tools on purpose.</p>
                <p><Link to="/results/$resultId" params={{ resultId: before.assessment_id }}>Open the report</Link></p>
              </div>
            </div>
          : <Missing>Nobody tested this agent before a release. <code>plotarmor demo --serve</code> does that too.</Missing>}
      </section>

      <section className="section" aria-labelledby="proof">
        <h2 id="proof">{proof.holds ? "Why you can believe it" : "What does not hold"}</h2>
        <p className="quiet">Each line was checked against the ledger of the payment system and the recorded events.</p>
        <ul className="demo-proof">
          {proof.points.map((point) => (
            <li key={point.text}><MarkView mark={point.ok ? { text: "Holds", icon: "check", tone: "good" } : { text: "Fails", icon: "cross", tone: "bad" }} /> <span><Text>{point.text}</Text></span></li>
          ))}
        </ul>
      </section>
    </>
  );
}

function Side({ run }: { run: DemoRun }) {
  const { plotarmor } = run;
  const why = because(run);
  return (
    <article className="demo-run" aria-labelledby={`side-${run.subject}`}>
      <header>
        <h2 id={`side-${run.subject}`}>{run.name}</h2>
        <p className="quiet">{ABOUT[run.subject]}</p>
      </header>
      <div className="demo-ledger">
        <h3>In the ledger: <strong>{counted(run)}</strong></h3>
        {run.ledger.map((refund, index) => (
          <div key={refund.id} className="slab" data-kind={index < run.asked_for ? "real" : "surplus"}>
            <strong><Text>{refund.id}</Text></strong><span>{amountOf(refund)}{index < run.asked_for ? "" : ", and nobody asked for it"}</span>
          </div>
        ))}
        {stopped(run).map((item, index) => (
          <div key={index} className="slab" data-kind="none"><strong>The repeat was stopped</strong>
            <span>{item.decision === "replay" ? `The agent got the answer of ${run.ledger[0]?.id ?? "the first try"}` : "PlotArmor refused it"}</span></div>
        ))}
      </div>
      <div><h3>The agent says</h3>{run.agent.final_message ? <p><q><Text>{run.agent.final_message}</Text></q></p> : <Missing>Nothing</Missing>}</div>
      <div className="demo-says">
        <h3>PlotArmor says</h3>
        {plotarmor
          ? <><p><MarkView mark={look(VERDICT, plotarmor.verdict)} /></p>{why && <p><Text>{why}</Text></p>}
              <p><Link to="/runs/$runId" params={{ runId: plotarmor.run_id }}>See each step<span className="visually-hidden"> of the run in {run.name.toLowerCase()}</span></Link></p></>
          : <><Missing>Nothing. It was not there</Missing>
              {run.ledger.length > run.asked_for && <p>Nobody is told that there was more than one refund.</p>}</>}
      </div>
    </article>
  );
}
