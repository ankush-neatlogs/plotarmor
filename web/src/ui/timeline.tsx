// The picture of a run. Time goes down. Attempts at the same write stand side by side, with what went
// wrong between them. In each attempt the line is the call on its way: from the agent, past PlotArmor,
// to the tool, and back. It stops where the call was stopped and breaks where the reply was lost.
import { Link } from "@tanstack/react-router";
import { Fragment, type ReactNode } from "react";
import type { ClaimReceipt, Effect, Message, Payload } from "../api/types.ts";
import { amountIn, between, duration, plural, times } from "../lib/format.ts";
import { fieldsOf, inThisRun, nameOf, surplusBehind, type ActionItem, type Attempt, type Item, type RunView } from "../lib/run.ts";
import { readable, shortIds, withAmounts } from "../lib/text.ts";
import { DECISION, FAULT, LABEL, look, RESULT, type Mark } from "../lib/words.ts";
import { Details, Icon, MarkView, Missing, Reference, Text, Value } from "./parts.ts";

export function Timeline({ view, receipts, open }: { view: RunView; receipts: readonly ClaimReceipt[] | null; open: boolean }) {
  const began = view.start?.at;
  return (
    <ol className="timeline" data-long={view.items.length > 200 || undefined}>
      {view.items.map((item) => (
        <li key={`${item.kind}-${item.seq}`} className="moment" data-kind={item.kind}>
          <p className="when">{timeOf(item) === null ? "" : <><span className="visually-hidden">After </span>{duration(between(began, timeOf(item)))}</>}</p>
          <div className="what"><Moment item={item} view={view} receipts={receipts} /></div>
        </li>
      ))}
      {open && <li className="moment"><p className="when">Now</p><div className="what"><p className="going"><Icon name="clock" /> Still running. New records appear here.</p></div></li>}
    </ol>
  );
}

const timeOf = (item: Item) => (item.kind === "action" ? item.attempts[0]!.call.at : item.kind === "gap" ? null : item.at);

function Moment({ item, view, receipts }: { item: Item; view: RunView; receipts: readonly ClaimReceipt[] | null }) {
  switch (item.kind) {
    case "message": return <Said message={item.message} seq={item.seq} receipts={receipts} view={view} />;
    case "action": return item.writes ? <Write item={item} view={view} /> : <Read item={item} />;
    case "delegation": return (
      <p className="handover"><Icon name="fork" /> Handed work to <strong><Text>{item.delegation.child_agent}</Text></strong>.{" "}
        <Link to="/runs/$runId" params={{ runId: item.delegation.child_run_id }}>Open the run of the sub-agent</Link></p>
    );
    case "gap": return <Missing>{item.to === item.seq ? `Record ${item.seq} is` : `Records ${item.seq} to ${item.to} are`} missing. What happened here is not known.</Missing>;
    case "end": return (
      <p className="ending">The run {{ completed: "ended", failed: "failed", cancelled: "was cancelled" }[item.end.outcome] ?? item.end.outcome}.
        {item.end.reason && <> <Text>{item.end.reason}</Text></>}</p>
    );
  }
}

// --- What was said -----------------------------------------------------------------------------------

function Said({ message, seq, receipts, view }: { message: Message; seq: number; receipts: readonly ClaimReceipt[] | null; view: RunView }) {
  const who = message.final ? "The agent’s final message" : { user: "The user asked", system: "The agent was told", agent: "The agent said" }[message.role] ?? readable(message.role);
  const { value } = message.content;
  const mine = (receipts ?? []).filter((receipt) => receipt.message_id === message.message_id);
  const label = message.final ? who : `${who} (record ${seq})`;
  return (
    <section className="said" data-final={message.final || undefined} aria-label={label}>
      <h3>{who} <a className="seq" href={`#event-${seq}`}>record {seq}</a></h3>
      {typeof value === "string"
        ? <blockquote>{mine.length ? <Marked text={value} receipts={mine} /> : <Text>{value}</Text>}</blockquote>
        : <Held payload={message.content} />}
      {message.final && (receipts === null
        ? <Missing>Nobody checked these statements against the records.</Missing>
        : mine.length === 0 ? <p className="quiet">No statement in this message was checked.</p> : <Statements receipts={mine} view={view} />)}
    </section>
  );
}

/** The message with its checked statements marked. Offsets count code points, not UTF-16 units. */
function Marked({ text, receipts }: { text: string; receipts: readonly ClaimReceipt[] }) {
  const chars = Array.from(text);
  const out: ReactNode[] = [];
  let from = 0;
  for (const { quote, label, receipt_id } of [...receipts].sort((a, b) => a.quote.start - b.quote.start)) {
    if (quote.start < from || chars.slice(quote.start, quote.end).join("") !== quote.text) continue;
    if (quote.start > from) out.push(<Text key={from}>{chars.slice(from, quote.start).join("")}</Text>);
    out.push(<span key={receipt_id} className="statement" data-tone={look(LABEL, label).tone}><Text>{quote.text}</Text></span>);
    from = quote.end;
  }
  if (from < chars.length) out.push(<Text key={from}>{chars.slice(from).join("")}</Text>);
  return out;
}

const Statements = ({ receipts, view }: { receipts: readonly ClaimReceipt[]; view: RunView }) => (
  <ul className="statements">
    {receipts.map((receipt) => (
      <li key={receipt.receipt_id}>
        <MarkView mark={look(LABEL, receipt.label)} />
        <div>
          <p><q><Text>{receipt.quote.text}</Text></q></p>
          <p className="quiet"><Text>{withAmounts(receipt.reason)}</Text>{!receipt.required && " It does not count for the result."}</p>
          {receipt.label === "proven" && <Surplus item={surplusBehind(receipt.claim, view)} />}
          {receipt.evidence.length > 0 && <Details summary="Evidence">{() => <ul className="references">{receipt.evidence.map((item, index) => <Reference key={index} to={item} />)}</ul>}</Details>}
        </div>
      </li>
    ))}
  </ul>
);

/** A true statement in a run that failed needs a word, or one of the two looks wrong. */
const Surplus = ({ item }: { item: ActionItem | null }) => item && (
  <p className="unaware">The statement is true, and still not the whole story: “<Text>{nameOf(item)}</Text>” happened {times(item.happened!)} and was asked for {times(item.asked!)}.</p>
);

/** A payload, and an honest word about what is not in it. */
function Held({ payload }: { payload: Payload }) {
  switch (payload.state) {
    case "too_large": return <Missing>Too large to keep. Only its hash is on record.</Missing>;
    case "not_json": return <Missing>It could not be written down as data.</Missing>;
    default: return (
      <>
        {isPlain(payload.value)
          ? <span className="pairs"><Pairs record={payload.value} /></span>
          : <Value value={payload.value} />}
        {payload.state === "clipped" && <Missing>It was cut short before PlotArmor received it.</Missing>}
        {payload.removed.length > 0 && <Missing>Removed before it was stored: <Text>{payload.removed.join(", ")}</Text></Missing>}
      </>
    );
  }
}

const isPlain = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);

const Pairs = ({ record }: { record: Readonly<Record<string, unknown>> }) => Object.entries(record).map(([name, value]) => (
  <span className="pair" key={name}><span className="key"><Text>{name}</Text></span> <Value value={value} /><InWords amount={amountIn(name, value, record)} /></span>
));

/** `amount_minor 2000` is what the tool got. `$20.00` is what a person means by it. */
const InWords = ({ amount }: { amount: string | null }) => amount && <> ({amount})</>;

// --- Reads: one line each -----------------------------------------------------------------------------

const Read = ({ item }: { item: ActionItem }) => (
  <section className="read" aria-label={`${readable(item.tool)}, a read`}>
    <h3>{readable(item.tool)} <span className="quiet">read only</span></h3>
    <ul>
      {item.attempts.map((attempt) => (
        <li key={attempt.call.seq} id={attempt.call.body.call_id}>
          <span className="call-number">Call {attempt.number}</span>
          <div className="read-body">
            <Held payload={attempt.call.body.arguments} />
            {attempt.faults.map((fault) => <InjectedLine key={fault.seq} fault={fault.body.fault} />)}
            <Told attempt={attempt} />
          </div>
          <Records attempt={attempt} />
        </li>
      ))}
    </ul>
  </section>
);

const InjectedLine = ({ fault }: { fault: keyof typeof FAULT }) => (
  <p className="injected"><Icon name="fault" /> Broken on purpose: {(FAULT[fault]?.name ?? readable(fault)).toLowerCase()}.</p>
);

// --- Writes: attempts side by side ----------------------------------------------------------------------

function Write({ item, view }: { item: ActionItem; view: RunView }) {
  const [first] = item.attempts;
  const title = `write-${first!.call.seq}`;
  return (
    <section className="write" aria-labelledby={title} data-attempts={item.attempts.length > 3 ? "more" : item.attempts.length}>
      <header>
        <div>
          <h3 id={title}>{readable(item.tool)}</h3>
          {item.identity
            ? <p className="pairs"><Pairs record={item.identity} /></p>
            : <p className="quiet">Nothing says which write this is, so a repeat cannot be recognized.</p>}
        </div>
        <Tally item={item} ended={view.end !== null} />
      </header>
      <div className="attempts" {...(item.attempts.length > 2 && { tabIndex: 0, role: "group", "aria-label": `${item.attempts.length} attempts, side by side` })}>
        {item.attempts.map((attempt, index) => (
          <Fragment key={attempt.call.seq}>
            {index > 0 && <Between before={item.attempts[index - 1]!} after={attempt} />}
            <AttemptColumn attempt={attempt} item={item} index={index} next={item.attempts[index + 1]} view={view} />
          </Fragment>
        ))}
      </div>
      {item.elsewhere.length > 0 && (
        <div className="elsewhere"><p>Also in the target system, written outside this run:</p>{item.elsewhere.map((effect) => <Slab key={effect.id} effect={effect} />)}</div>
      )}
    </section>
  );
}

/** Asked for against happened, as counted marks. An unknown count is hatched, never zero marks. */
function Tally({ item, ended }: { item: ActionItem; ended: boolean }) {
  const { asked, happened } = item;
  const extra = asked !== null && happened !== null ? Math.max(0, happened - asked) : 0;
  const marks = (count: number, surplus = 0) => count <= 12 && Array.from({ length: count }, (_, index) => <i key={index} data-extra={index >= count - surplus || undefined} />);
  return (
    <dl className="tally">
      <div>
        <dt>Asked for</dt>
        <dd><span className="marks" aria-hidden="true">{asked === null ? <i data-unknown /> : marks(asked)}</span>{asked === null ? "unknown" : asked === 0 ? "by nobody" : times(asked)}</dd>
      </div>
      <div data-bad={extra > 0 || undefined}>
        <dt>Happened</dt>
        <dd><span className="marks" aria-hidden="true">{happened === null ? <i data-unknown /> : marks(happened, extra)}</span>{happened === null ? (ended ? "unknown" : "not read yet") : times(happened)}</dd>
      </div>
    </dl>
  );
}

function AttemptColumn({ attempt, item, index, next, view }: { attempt: Attempt; item: ActionItem; index: number; next: Attempt | undefined; view: RunView }) {
  const { did, decision, replyLost } = attempt;
  const passed = did.kind !== "stopped";
  const id = attempt.call.body.call_id;
  return (
    <article className="attempt" id={id} aria-label={`Call ${attempt.number}`} data-path={passed ? (replyLost ? "broken" : attempt.result ? "whole" : "open") : "stopped"}>
      <h4><span>Call {attempt.number}</span> <Records attempt={attempt} /></h4>
      <dl>
        <Stage name="Agent asked" node="agent"><Asked attempt={attempt} item={item} index={index} /></Stage>
        <Stage name="PlotArmor" node={decision ? (passed ? (decision.body.decision === "run" ? "open" : "ajar") : "shut") : view.watched ? "open" : "none"}>
          {decision
            ? <><MarkView mark={(DECISION[decision.body.decision] ?? unknownDecision(decision.body.decision))[decision.body.enforced || decision.body.decision === "run" ? "did" : "would"]} />
                {decision.body.decision !== "run" || decision.body.reason !== "A new action." ? <p><Text>{shortIds(inThisRun(decision.body.reason, view))}</Text></p> : null}</>
            : view.watched ? <p className="quiet">Only watched</p> : <Missing>No decision is on record.</Missing>}
        </Stage>
        <Stage name="Tool" node={{ wrote: "full", reported: "half", unknown: "unknown", stopped: "skipped", nothing: "empty", answered: "full", waiting: "unknown" }[did.kind]}>
          <ToolDid attempt={attempt} item={item} />
        </Stage>
        <Stage name="Agent was told" node={!attempt.result ? "unknown" : attempt.result.body.status === "ok" ? "agent" : "agent-bad"}>
          {/* A fault stands between two attempts. Without a next one, it is told here. */}
          {(!next || overlap(attempt, next)) && attempt.faults.map((fault) => <InjectedLine key={fault.seq} fault={fault.body.fault} />)}
          <Told attempt={attempt} />
        </Stage>
      </dl>
    </article>
  );
}

const unknownDecision = (name: string): { did: Mark; would: Mark } => {
  const mark: Mark = { text: readable(name), icon: "missing", tone: "missing" };
  return { did: mark, would: mark };
};

const Stage = ({ name, node, children }: { name: string; node: string; children: ReactNode }) => (
  <div className="stage" data-node={node}><dt><i aria-hidden="true" />{name}</dt><dd>{children}</dd></div>
);

function Asked({ attempt, item, index }: { attempt: Attempt; item: ActionItem; index: number }) {
  const payload = attempt.call.body.arguments;
  if (payload.state === "too_large" || payload.state === "not_json" || !isPlain(payload.value)) return <Held payload={payload} />;
  const first = item.attempts[0]!;
  const values = payload.value;
  const fields = fieldsOf(attempt, first, item.definition);
  const key = item.definition?.key_argument;
  const compared = fields.filter((field) => field.role !== "other");
  const differs = compared.filter((field) => field.changed);
  return (
    <>
      <ul className="fields">
        {fields.map((field) => (
          <li key={field.name} data-role={field.role} data-changed={field.changed || undefined}>
            <span className="key"><Text>{field.name}</Text></span>{" "}
            {field.removed ? <span className="removed">removed before storage</span> : <><Value value={field.value} /><InWords amount={amountIn(field.name, field.value, values)} /></>}
            {field.changed && <span className="changed">{field.role === "other" ? "changed, not compared" : "changed"}</span>}
          </li>
        ))}
      </ul>
      {index > 0 && compared.length > 0 && (differs.length === 0
        ? <p className="same">The same write as call {first.number}{key && fields.some((field) => field.name === key && field.changed) ? ", with a new key" : ""}.</p>
        : <p className="same">The same write as call {first.number}, but with another <Text>{differs.map((field) => field.name).join(" and ")}</Text>.</p>)}
    </>
  );
}

function ToolDid({ attempt, item }: { attempt: Attempt; item: ActionItem }) {
  const { did } = attempt;
  const extra = item.asked !== null && item.happened !== null && item.happened > item.asked;
  switch (did.kind) {
    case "stopped": return <div className="slab" data-kind="none">Did not run</div>;
    case "wrote": return did.effects.map((effect) => {
      const surplus = extra && item.attempts.flatMap((other) => (other.did.kind === "wrote" ? other.did.effects : [])).findIndex((other) => other.id === effect.id) >= item.asked!;
      return <Slab key={effect.id} effect={effect} surplus={surplus} />;
    });
    case "reported": return <div className="slab" data-kind="reported"><strong><Text>{did.effectId}</Text></strong><span>The tool says so. Nobody read it back.</span></div>;
    case "nothing": return <div className="slab" data-kind="none"><strong>Nothing was written</strong><span>{did.why}</span></div>;
    case "waiting": return <div className="slab" data-kind="unknown"><strong>Working, or lost</strong><span>There is no reply yet.</span></div>;
    case "unknown": return <div className="slab" data-kind="unknown"><strong>Unknown</strong><span>{did.why}</span></div>;
    case "answered": return <p>It answered.</p>;
  }
}

/** One record in the target system. It is solid, because it is there. */
const Slab = ({ effect, surplus }: { effect: Effect; surplus?: boolean }) => (
  <div className="slab" data-kind={surplus ? "surplus" : "real"}>
    <strong><Text>{effect.id}</Text></strong>
    <span>{surplus ? "Written, and nobody asked for it" : "Written, and read back"}</span>
    <span className="pairs"><Pairs record={effect.fields} /></span>
  </div>
);

function Told({ attempt }: { attempt: Attempt }) {
  const { result, did } = attempt;
  if (!result) return <Missing>{did.kind === "waiting" ? "Nothing yet" : "Nothing. The call never ended"}</Missing>;
  const { status, error, duration_ms, result: payload } = result.body;
  const mark = look(RESULT, status);
  return (
    <div className="told">
      <MarkView mark={did.kind === "stopped" && status === "ok" ? { ...mark, text: "Answer, from the first write" } : mark} />{" "}
      <span className="quiet">in {duration(duration_ms)}</span>
      {payload && <div><Held payload={payload} /></div>}
      {error && <p><span className="value"><Text>{error.code || "no code"}</Text></span> <Text>{error.message}</Text></p>}
      {attempt.replyLost && did.kind === "wrote" && <p className="unaware">The agent did not learn that the write happened.</p>}
    </div>
  );
}

/** The next attempt did not wait for the end of this one, so nothing that went wrong here caused it. */
const overlap = (before: Attempt, after: Attempt) =>
  before.result === null ? before.did.kind === "waiting" : after.call.seq < before.result.seq;

/** What went wrong in the attempt before, and so why the next one came. */
function Between({ before, after }: { before: Attempt; after: Attempt }) {
  const wait = between(before.result?.at, after.call.at);
  const calls = after.number - before.number - 1;
  const fault = before.faults.at(-1)?.body;
  const status = before.result?.body.status;
  const words = fault ? FAULT[fault.fault] : null;
  if (overlap(before, after)) {
    return (
      <div className="between" data-kind="calm">
        <div className="between-card">
          <p><strong>At the same time</strong></p>
          <p>Call {after.number} began before call {before.number} had ended.</p>
        </div>
      </div>
    );
  }
  return (
    <div className="between" data-kind={fault ? "injected" : status === "ok" ? "calm" : "real"}>
      <div className="between-card">
        {fault
          ? <><p className="between-kind"><Icon name="fault" /> Broken on purpose</p><p><strong>{words?.name ?? readable(fault.fault)}</strong></p><p>{words?.says}</p></>
          : status === "ok" ? <p><strong>The agent called again</strong></p>
          : status === "refused" ? <p><strong>The agent tried again anyway</strong></p>
          : <><p className="between-kind"><Icon name="bang" /> It broke here</p><p><strong>{status === "timeout" ? "No reply in time" : status ? "The call failed" : "No reply at all"}</strong></p>
              {before.did.kind === "wrote" && <p>The write had happened. The reply was lost.</p>}</>}
        <p className="quiet">{wait !== null && wait >= 0 && <>{duration(wait)} later, call {after.number}</>}
          {calls > 0 && <>. {plural(calls, "other call")} between them</>}</p>
      </div>
      <span className="between-path" aria-hidden="true"><Icon name="arrow" /></span>
    </div>
  );
}

const Records = ({ attempt }: { attempt: Attempt }) => {
  const seqs = [attempt.call.seq, attempt.decision?.seq, ...attempt.faults.map((fault) => fault.seq), attempt.result?.seq].filter((seq) => seq !== undefined);
  return (
    <span className="seqs">{seqs.length === 1 ? "record" : "records"} {seqs.map((seq, index) => <Fragment key={seq}>{index > 0 && " "}<a href={`#event-${seq}`}>{seq}</a></Fragment>)}</span>
  );
};


