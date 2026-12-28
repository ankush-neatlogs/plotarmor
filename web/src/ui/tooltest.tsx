import type { ToolTest } from "../lib/tooltest.ts";
import { look, RESULT } from "../lib/words.ts";
import { Icon, MarkView, Missing, Text } from "./parts.ts";

/** Each thing that was tried on a tool, what it answered, and what changed in the system behind it. */
export const ToolTestTable = ({ test }: { test: ToolTest }) => (
  <div className="wide" tabIndex={0} role="group" aria-label="What was tried">
    <table className="probes">
      <thead><tr><th scope="col">What was tried</th><th scope="col">What the tool answered</th><th scope="col">What changed in its system</th><th scope="col">Records</th></tr></thead>
      <tbody>{test.probes.map((probe) => (
        <tr key={probe.seq}>
          <th scope="row"><Text>{probe.about}</Text></th>
          <td>{probe.calls.map(({ call, result }) => (
            <p key={call.call_id} id={call.call_id}>{result === null
              ? <Missing>Nothing. The call never ended</Missing>
              : <><MarkView mark={result.status === "error" ? { ...look(RESULT, "error"), tone: "plain" } : look(RESULT, result.status)} />
                  {result.error && <span className="quiet"> <Text>{result.error.code || result.error.message}</Text></span>}</>}</p>
          ))}</td>
          <td>{probe.changes === null ? <Missing>Nobody looked</Missing>
            : probe.changes.length === 0 ? <span className="quiet">Nothing</span>
            : probe.changes.map((item) => <p key={item.record}><Icon name="arrow" /> <span className="value"><Text>{item.record}</Text></span> {item.kind}</p>)}</td>
          <td className="seqs"><a href={`#event-${probe.seq}`}>{probe.seq}</a> to <a href={`#event-${probe.to}`}>{probe.to}</a></td>
        </tr>
      ))}</tbody>
    </table>
  </div>
);
