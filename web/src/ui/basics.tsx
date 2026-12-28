import { useState, type ReactNode, type SyntheticEvent } from "react";
import { dateTime, fromNow } from "../lib/format.ts";
import { parts, short } from "../lib/text.ts";
import type { IconName, Mark } from "../lib/words.ts";

const PATHS: Record<IconName, string> = {
  check: "M3 8.5l3.2 3.2L13 4.8",
  cross: "M4 4l8 8M12 4l-8 8",
  conflict: "M2.500 5h8M8 2.500L10.500 5L8 7.500M13.500 11h-8M8 8.500L5.500 11L8 13.500",
  missing: "M5 5.500a3 3 0 1 1 4.300 2.700c-1 .5-1.300 1-1.300 2M8 13.200v.1",
  bang: "M8 2.500L14 13H2zM8 6.500v3M8 11.300v.2",
  dash: "M4 8h8",
  clock: "M8 2.500a5.500 5.500 0 1 0 0 11a5.500 5.500 0 0 0 0-11M8 5v3.200l2.200 1.300",
  stop: "M8 1.500v5M2.500 8.500h11M8 12v2.500",
  fault: "M9 1.500L4 9h4l-1 5.500L12 7H8z",
  lock: "M4 7.500h8V13H4zM5.500 7.500V5a2.500 2.500 0 0 1 5 0v2.500",
  link: "M6.500 9.500l3-3M5 7L3.500 8.500a2.500 2.500 0 0 0 4 4L9 11M7 5l1.500-1.500a2.500 2.500 0 0 1 4 4L11 9",
  fork: "M4 2.500v11M4 6c0 3 8 1 8 5v2.500",
  arrow: "M3 8h10M9 4l4 4l-4 4",
};

export const Icon = ({ name }: { name: IconName }) => (
  <svg className="icon" viewBox="0 0 16 16" aria-hidden="true"><path d={PATHS[name]} /></svg>
);

/** A status: always a shape and a word, and only then a color. */
export const MarkView = ({ mark, large }: { mark: Mark; large?: boolean }) => (
  <span className={large ? "mark mark-large" : "mark"} data-tone={mark.tone}>
    <Icon name={mark.icon} />
    <span>{mark.text}</span>
  </span>
);

/** Text from a run. Characters that cannot be seen, or that turn the text around, are shown as codes. */
export const Text = ({ children }: { children: string }) => (
  <bdi>
    {parts(children).map((part, index) => part.hidden
      ? <span key={index} className="hidden-char" title="A character that would not be visible">{part.text}</span>
      : part.text)}
  </bdi>
);

/** A sentence with an id in it. A short id such as order-3077 is not broken in two. */
export const Sentence = ({ children }: { children: string }) => children.split(" ").map((word, index) => (
  <span key={index}>{index > 0 && " "}{word.length <= 18 && word.includes("-") ? <span className="whole"><Text>{word}</Text></span> : <Text>{word}</Text>}</span>
));

export const Value = ({ value }: { value: unknown }) => <span className="value"><Text>{short(value)}</Text></span>;

export const Time = ({ at, ago }: { at: number | null; ago?: boolean }) => {
  if (at === null) return <Missing>Not recorded</Missing>; // an imported run can lack its times
  const iso = new Date(at).toISOString();
  return <time dateTime={iso} title={ago ? dateTime(at) : iso}>{ago ? fromNow(at, Date.now()) : dateTime(at)}</time>;
};

/** Its content is built when it is opened: a run can be large. */
export function Details({ summary, children, ...props }: { summary: ReactNode; children: () => ReactNode; id?: string; className?: string }) {
  const [open, setOpen] = useState(false);
  return (
    <details {...props} onToggle={(event: SyntheticEvent<HTMLDetailsElement>) => event.currentTarget.open && setOpen(true)}>
      <summary>{summary}</summary>
      {open && <div className="details-body">{children()}</div>}
    </details>
  );
}

export const Json = ({ value, label }: { value: unknown; label: string }) => (
  <pre tabIndex={0} role="group" aria-label={label}><Text>{JSON.stringify(value, null, 2) ?? "undefined"}</Text></pre>
);

/** Evidence that is not there. It never looks like a zero, a blank or a pass. */
export const Missing = ({ children }: { children: ReactNode }) => (
  <p className="missing"><Icon name="missing" /><span>{children}</span></p>
);

export const Facts = ({ children }: { children: ReactNode }) => <dl className="facts">{children}</dl>;
export const Fact = ({ name, children }: { name: string; children: ReactNode }) => (
  <div><dt>{name}</dt><dd>{children}</dd></div>
);
