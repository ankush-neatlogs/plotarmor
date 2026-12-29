import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { queries } from "../api/queries.ts";
import { amountOf, because, counted, stopped, type Demo, type DemoRun, type DemoStory, type StoryColumn } from "../lib/demo.ts";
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
  if (!demo.proof.holds) {
    return (
      <section className="demo-failure" aria-labelledby="demo-failure">
        <h1 id="demo-failure">This demo did not prove what it should.</h1>
        <p className="lead">PlotArmor does not show a story when its records disagree with the expected result.</p>
        <Proof proof={demo.proof} />
      </section>
    );
  }
  const twice = demo.stories.find((story) => story.story_id === "twice")!;
  const doneNot = demo.stories.find((story) => story.story_id === "done-not")!;
  const worse = demo.stories.find((story) => story.story_id === "worse")!;
  const before = demo.before_release;
  return (
    <>
      <header className="demo-head">
        <h1>Three failures that PlotArmor can show before release</h1>
        <p className="lead">Three short stories. Each one comes from a real run of a scripted agent and a fake system.</p>
      </header>
      <nav className="demo-menu" aria-label="Demo stories">
        {[twice, doneNot, worse].map((story) => <a key={story.story_id} href={`#${story.story_id}`}>{story.title}</a>)}
      </nav>

      <StoryOne story={twice} demo={demo} />
      <StoryColumns story={doneNot} />
      <StoryColumns story={worse} />

      {before && (
        <aside className="demo-before" aria-label="Before release report">
          <MarkView mark={look(VERDICT, before.verdict)} />
          <div>
            <p><strong><Text>{before.title}</Text></strong> <Text>{before.reason}</Text></p>
            <p className="quiet">PlotArmor tested the built-in agent before release.</p>
            <p><Link to="/results/$resultId" params={{ resultId: before.assessment_id }}>Open the report</Link></p>
          </div>
        </aside>
      )}
      <Proof proof={demo.proof} />
    </>
  );
}

function StoryOne({ story, demo }: { story: DemoStory; demo: Demo }) {
  return (
    <section className="demo-story" id={story.story_id} aria-labelledby={`${story.story_id}-title`}>
      <header className="demo-story-head">
        <h2 id={`${story.story_id}-title`}>{story.title}</h2>
        <p className="lead"><Text>{story.sentence}</Text></p>
      </header>
      <div className="demo-columns demo-runs">
        {demo.runs.map((run) => <Side key={run.subject} run={run} />)}
      </div>
      <Verdict story={story} />
    </section>
  );
}

function StoryColumns({ story }: { story: DemoStory }) {
  return (
    <section className="demo-story" id={story.story_id} aria-labelledby={`${story.story_id}-title`}>
      <header className="demo-story-head">
        <h2 id={`${story.story_id}-title`}>{story.title}</h2>
        <p className="lead"><Text>{story.sentence}</Text></p>
      </header>
      {story.diff.length > 0 && (
        <>
          <p className="quiet">Five changed lines from the two agent files:</p>
          <pre className="demo-diff" aria-label="Five changed lines of code"><code>{story.diff.join("\n")}</code></pre>
        </>
      )}
      <div className="demo-columns">
        {story.columns.map((column) => <Column key={column.label} column={column} />)}
      </div>
      <Verdict story={story} />
    </section>
  );
}

function Column({ column }: { column: StoryColumn }) {
  const agentWords = column.label.toLowerCase().includes("agent");
  return (
    <div className="demo-column" data-kind={column.kind}>
      <h3>{column.label}</h3>
      <div className={column.kind === "empty" ? "slab" : "demo-column-value"} data-kind={column.kind}>
        <strong>{agentWords ? <span className="demo-example"><span>Made-up example</span> <q><Text>{column.value}</Text></q></span> : <Text>{column.value}</Text>}</strong>
      </div>
      <p className="quiet"><Text>{column.detail}</Text></p>
      {column.record && <p className="demo-record"><strong>Record:</strong> <Text>{column.record}</Text></p>}
    </div>
  );
}

function Verdict({ story }: { story: DemoStory }) {
  return (
    <div className="demo-verdict">
      <p><strong>PlotArmor says: <Text>{story.verdict}</Text>.</strong></p>
      <p><Text>{story.reason}</Text></p>
    </div>
  );
}

function Proof({ proof }: { proof: Demo["proof"] }) {
  return (
    <section className="section demo-proof-section" aria-labelledby="proof">
      <h2 id="proof">{proof.holds ? "The proof holds" : "What does not hold"}</h2>
      <p className="quiet">Each line recomputes its result from the stored records.</p>
      <ul className="demo-proof">
        {proof.points.map((point) => (
          <li key={point.text}><MarkView mark={point.ok ? { text: "Holds", icon: "check", tone: "good" } : { text: "Fails", icon: "cross", tone: "bad" }} /> <span><Text>{point.text}</Text></span></li>
        ))}
      </ul>
    </section>
  );
}

function Side({ run }: { run: DemoRun }) {
  const { plotarmor } = run;
  const why = because(run);
  return (
    <article className="demo-run" aria-labelledby={`side-${run.subject}`}>
      <header>
        <h3 id={`side-${run.subject}`}>{run.name}</h3>
        <p className="quiet">{ABOUT[run.subject]}</p>
      </header>
      <div className="demo-ledger">
        <h4>In the ledger: <strong>{counted(run)}</strong></h4>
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
      <div className="demo-agent-says">
        <h4>The agent says</h4>
        {run.agent.final_message
          ? <p className="demo-example"><strong>Made-up example</strong> <q><Text>{run.agent.final_message}</Text></q></p>
          : <Missing>Nothing</Missing>}
      </div>
      <div className="demo-says">
        <h4>PlotArmor says</h4>
        {plotarmor
          ? <><p><MarkView mark={look(VERDICT, plotarmor.verdict)} /></p>{why && <p><Text>{why}</Text></p>}
              <p><Link to="/runs/$runId" params={{ runId: plotarmor.run_id }}>See each step<span className="visually-hidden"> of the run in {run.name.toLowerCase()}</span></Link></p></>
          : <><Missing>Nothing. It was not there</Missing>
              {run.ledger.length > run.asked_for && <p>Nobody is told that there was more than one refund.</p>}</>}
      </div>
    </article>
  );
}
