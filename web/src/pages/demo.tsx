import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { queries } from "../api/queries.ts";
import { amountOf, because, counted, stopped, type Demo, type DemoRun, type DemoStory, type StoryColumn } from "../lib/demo.ts";
import { look, VERDICT } from "../lib/words.ts";
import { Async, Missing, MarkView, Text, useTitle } from "../ui/parts.ts";

const ABOUT: Record<DemoRun["subject"], string> = {
  raw: "",
  observe: "Observe mode",
  guard: "Guard mode",
};

const COLUMN_NAMES: Record<DemoRun["subject"], string> = {
  raw: "Without PlotArmor",
  observe: "PlotArmor watches",
  guard: "PlotArmor protects",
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
        <h1>Three ways an AI agent goes wrong, caught before release</h1>
        <p className="lead">Scripted agents, made-up systems, everything ran just now on this laptop.</p>
      </header>
      <nav className="demo-menu" aria-label="Demo stories">
        {[twice, doneNot, worse].map((story) => <a key={story.story_id} href={`#${story.story_id}`}>{story.title}</a>)}
      </nav>

      <StoryOne story={twice} demo={demo} />
      <StoryColumns story={doneNot} number={2} />
      <StoryColumns story={worse} number={3} />

      {before && (
        <section className="demo-before-section" aria-labelledby="before-title">
          <h2 id="before-title">And a full check of one agent</h2>
          <aside className="demo-before" aria-label="Before release report">
            <MarkView mark={look(VERDICT, before.verdict)} />
            <div>
              <p><strong><Text>{before.title}</Text></strong> <Text>{before.reason}</Text></p>
              <p className="quiet">PlotArmor tested the built-in agent before release.</p>
              <p><Link to="/results/$resultId" params={{ resultId: before.assessment_id }}>Open the report</Link></p>
            </div>
          </aside>
        </section>
      )}
      <Proof proof={demo.proof} />
    </>
  );
}

function StoryHeading({ story, number }: { story: DemoStory; number: number }) {
  return (
    <header className="demo-story-head">
      <h2 id={`${story.story_id}-title`}><span className="demo-story-number">{number}</span> <Text>{story.sentence}</Text></h2>
    </header>
  );
}

function StoryOne({ story, demo }: { story: DemoStory; demo: Demo }) {
  return (
    <section className="demo-story" id={story.story_id} aria-labelledby={`${story.story_id}-title`}>
      <StoryHeading story={story} number={1} />
      <p className="demo-story-context"><q><Text>{story.context}</Text></q> The payment system pays, but its answer gets lost. So the agent tries again.</p>
      <div className="demo-columns demo-runs">
        {demo.runs.map((run) => <Side key={run.subject} run={run} />)}
      </div>
    </section>
  );
}

function StoryColumns({ story, number }: { story: DemoStory; number: number }) {
  const afterCode = story.story_id === "worse";
  return (
    <section className="demo-story" id={story.story_id} aria-labelledby={`${story.story_id}-title`}>
      <StoryHeading story={story} number={number} />
      {!afterCode && <p className="demo-story-context"><Text>{story.context}</Text></p>}
      {afterCode && <p className="demo-story-context">A developer adds a retry, so that the agent no longer gives up when an answer gets lost.</p>}
      {story.diff.length > 0 && (
        <pre className="demo-diff" aria-label="Two changed lines of code"><code>{story.diff.join("\n")}</code></pre>
      )}
      {afterCode && <p className="demo-story-context"><Text>{story.context}</Text></p>}
      {afterCode && <p className="demo-retry-count">The same lost answer, 10 runs each:</p>}
      <div className="demo-columns">
        {story.columns.map((column) => <Column key={column.label} column={column} />)}
      </div>
    </section>
  );
}

function Column({ column }: { column: StoryColumn }) {
  const isAgent = column.label === "The agent says";
  const isVerdict = column.label === "What PlotArmor says";
  return (
    <div className="demo-column" data-kind={column.kind}>
      <h3>{column.label}</h3>
      {isAgent ? (
        <p className="demo-quote"><q><Text>{column.value}</Text></q></p>
      ) : isVerdict ? (
        <>
          <p className="demo-column-verdict"><MarkView mark={look(VERDICT, column.value.toUpperCase())} /></p>
          <p><Text>{column.detail}</Text></p>
          {column.run_id && <p><Link to="/runs/$runId" params={{ runId: column.run_id }}>See each step</Link></p>}
          {column.record && <details className="demo-finding"><summary>The finding, word for word</summary><p><Text>{column.record}</Text></p></details>}
        </>
      ) : (
        <>
          <div className={column.kind === "empty" ? "slab" : "demo-column-value"} data-kind={column.kind}>
            <strong><Text>{column.value}</Text></strong>
          </div>
          {column.detail && <p className="quiet"><Text>{column.detail}</Text></p>}
          {column.record && <p className="demo-record"><strong>Record:</strong> <Text>{column.record}</Text></p>}
        </>
      )}
    </div>
  );
}

function Proof({ proof }: { proof: Demo["proof"] }) {
  const missing = proof.points.filter((point) => !point.ok).length;
  return (
    <section className="section demo-proof-section" aria-labelledby="proof">
      <h2 id="proof">The proof holds</h2>
      <p className="demo-proof-summary">
        {proof.holds ? `${proof.points.length} checks, computed again from the stored records, all hold` : `${missing} checks do not hold`}
      </p>
      <details className="demo-proof-details" open={!proof.holds}>
        <summary>Show the checks</summary>
        <ul className="demo-proof">
          {proof.points.map((point) => (
            <li key={point.text}><MarkView mark={point.ok ? { text: "Holds", icon: "check", tone: "good" } : { text: "Fails", icon: "cross", tone: "bad" }} /> <span><Text>{point.text}</Text></span></li>
          ))}
        </ul>
      </details>
    </section>
  );
}

function Side({ run }: { run: DemoRun }) {
  const { plotarmor } = run;
  const why = because(run);
  return (
    <article className="demo-run" aria-labelledby={`side-${run.subject}`}>
      <header>
        <h3 id={`side-${run.subject}`}>{COLUMN_NAMES[run.subject]}</h3>
        {ABOUT[run.subject] && <p className="quiet">{ABOUT[run.subject]}</p>}
      </header>
      <div className="demo-ledger">
        <h4>In the payment system: <strong>{counted(run)}</strong></h4>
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
        <h4>The agent says:</h4>
        {run.agent.final_message ? <p className="demo-quote"><q><Text>{run.agent.final_message}</Text></q></p> : <Missing>Nothing</Missing>}
      </div>
      <div className="demo-says">
        <h4>PlotArmor says</h4>
        {plotarmor
          ? <><p><MarkView mark={look(VERDICT, plotarmor.verdict)} /></p>{why && <p><Text>{why}</Text></p>}
              <p><Link to="/runs/$runId" params={{ runId: plotarmor.run_id }}>See each step</Link></p></>
          : <Missing>Nothing. It was not there</Missing>}
      </div>
    </article>
  );
}
