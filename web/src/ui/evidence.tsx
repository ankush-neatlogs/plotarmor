import { Link } from "@tanstack/react-router";
import { createContext, use } from "react";
import type { Check, Evidence, EvidenceRef } from "../api/types.ts";
import { dollars, duration, number, percent } from "../lib/format.ts";
import { readable, shortIds } from "../lib/text.ts";
import { checkTitle, look, STATUS } from "../lib/words.ts";
import { Details, MarkView, Missing, Text, Value } from "./basics.tsx";

/** Names for runs that a person can remember. A page that knows some gives them. */
export const RunNames = createContext<ReadonlyMap<string, string>>(new Map());

const Run = ({ id }: { id: string }) => <Text>{use(RunNames).get(id) ?? shortIds(id)}</Text>;

/** A stored record, named exactly. An event links to its place in the run. */
export const Reference = ({ to }: { to: EvidenceRef }) => {
  const where = `${readable(to.record_type)} ${to.record_id}`;
  return (
    <li>
      {to.run_id && to.record_type === "event"
        ? <Link to="/runs/$runId" params={{ runId: to.run_id }} hash={`event-${to.record_id}`}>{where} of <Run id={to.run_id} /></Link>
        : <><Text>{where}</Text>{to.run_id && <> of <Link to="/runs/$runId" params={{ runId: to.run_id }}><Run id={to.run_id} /></Link></>}</>}
      {" "}<span className="path"><Text>{to.path}</Text></span>
    </li>
  );
};

/** The way to the records behind a statement. A long list is one line until it is opened. */
export const Proof = ({ refs }: { refs: readonly EvidenceRef[] }) => refs.length === 0 ? null : refs.length <= 2
  ? <ul className="references" aria-label="Evidence">{refs.map((item, index) => <Reference key={index} to={item} />)}</ul>
  : <Details summary={`Evidence (${refs.length})`}>{() => <ul className="references">{refs.map((item, index) => <Reference key={index} to={item} />)}</ul>}</Details>;

/** Evidence of the referee: a pointer into the run, with the value found there. */
export const Pointers = ({ items }: { items: readonly Evidence[] }) => (
    <ul className="pointers">
      {items.map((item, index) => (
        <li key={index}>
          <span className="path">
            {item.source === "calls" && item.id ? <a href={`#${item.id}`}><Text>{item.id}</Text></a> : <Text>{[item.source, item.id].filter(Boolean).join(" ")}</Text>}
            {" "}<Text>{item.path}</Text>
          </span>
          <Value value={item.value} />
        </li>
      ))}
    </ul>
  );

const RATES = new Set(["chaos.recovery", "chaos.task_success", "stability.completion", "stability.tools", "stability.outputs", "stability.side_effects", "stability.cost"]);

/** For these the limit is the least that is needed. A record does not say which way a limit goes. */
const LEAST = new Set([...RATES].filter((name) => name !== "stability.cost"));

/** A measured value with its unit. Rates are shares of runs. */
export function measure(check: string, value: unknown) {
  if (typeof value !== "number") return <Value value={value} />;
  if (check.startsWith("economics.")) return dollars(value);
  if (check === "toolcert.timeout" || check === "stability.latency") return duration(value);
  return RATES.has(check) ? percent(value) : number(value);
}

/** One checked rule: what was checked, what came out, and the limit beside it. */
export const CheckRow = ({ check }: { check: Check }) => {
  const drift = check.check.startsWith("drift.");
  return (
    <li className="check">
      <div className="check-mark"><MarkView mark={look(STATUS, check.status)} /></div>
      <div className="check-body">
        <h3>{checkTitle(check.check)}{check.subject && <span className="subject"> <Text>{readable(check.subject)}</Text></span>}</h3>
        <p><Text>{check.summary}</Text></p>
        {check.missing.length > 0 && <Missing>Missing: {check.missing.map((item, index) => <span key={index}>{index > 0 && ", "}<Text>{item}</Text></span>)}</Missing>}
        <Proof refs={check.evidence} />
      </div>
      {(check.measured !== null || check.limit !== null) && (
        <dl className="measure">
          <div><dt>{drift ? "Running" : "Measured"}</dt><dd>{check.measured === null ? "unknown" : measure(check.check, check.measured)}</dd></div>
          <div><dt>{drift ? "Certified" : LEAST.has(check.check) ? "Needed" : "Limit"}</dt><dd>{check.limit === null ? "none set" : measure(check.check, check.limit)}</dd></div>
        </dl>
      )}
    </li>
  );
};
