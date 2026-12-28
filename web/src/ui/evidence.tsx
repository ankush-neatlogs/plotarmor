import { Link } from "@tanstack/react-router";
import type { Check, Evidence, EvidenceRef } from "../api/types.ts";
import { money, number } from "../lib/format.ts";
import { readable } from "../lib/text.ts";
import { checkTitle, look, STATUS } from "../lib/words.ts";
import { MarkView, Missing, Text, Value } from "./basics.tsx";

/** A stored record, named exactly. An event links to its place in the run. */
export const Reference = ({ to }: { to: EvidenceRef }) => {
  const where = `${readable(to.record_type)} ${to.record_id}`;
  return (
    <li>
      {to.run_id && to.record_type === "event"
        ? <Link to="/runs/$runId" params={{ runId: to.run_id }} hash={`event-${to.record_id}`}>{where} of <Text>{to.run_id}</Text></Link>
        : <><Text>{where}</Text>{to.run_id && <> of <Link to="/runs/$runId" params={{ runId: to.run_id }}><Text>{to.run_id}</Text></Link></>}</>}
      {" "}<span className="path"><Text>{to.path}</Text></span>
    </li>
  );
};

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

const measure = (check: string, value: unknown) =>
  typeof value !== "number" ? <Value value={value} /> : check.startsWith("economics.") ? money(value) : number(value);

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
        {check.evidence.length > 0 && <ul className="references" aria-label="Evidence">{check.evidence.map((item, index) => <Reference key={index} to={item} />)}</ul>}
      </div>
      {(check.measured !== null || check.limit !== null) && (
        <dl className="measure">
          <div><dt>{drift ? "Running" : "Measured"}</dt><dd>{check.measured === null ? "unknown" : measure(check.check, check.measured)}</dd></div>
          <div><dt>{drift ? "Certified" : "Limit"}</dt><dd>{check.limit === null ? "none set" : measure(check.check, check.limit)}</dd></div>
        </dl>
      )}
    </li>
  );
};
