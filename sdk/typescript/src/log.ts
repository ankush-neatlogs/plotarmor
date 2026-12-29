// The one writer of a run's events. Nothing in it throws: what goes wrong is counted and told.
import { check, Invalid } from "./check.ts";
import type { Event, RunContext, RunEnded, ToolDef } from "./contract.ts";
import type { EventSink } from "./files.ts";
import { errorName } from "./payload.ts";

export type Body = Event["body"];
export type Warn = (text: string) => void;

/**
 * The time for the events of a run and of its sub-agents. Each has its own numbers. `seen` of a reading
 * says which calls it covers, whatever the clock says. For all other questions between two runs, and for a
 * reader that does not know `seen`, the time tells what came first: when both have an event in one
 * millisecond, the later one gets the next.
 */
export class Clock {
  #last = 0;
  #by = "";

  next(runId: string): number {
    const least = runId === this.#by ? this.#last : this.#last + 1;
    this.#by = runId;
    return (this.#last = Math.max(Date.now(), least));
  }
}

/**
 * Numbers the events of one run and stores each before `record` returns. An event that cannot be
 * stored is counted, and the next one takes its number. `run_ended` holds the count, and with any
 * number but 0 the checks are `not_assessed`. If the end cannot be stored either, there is no end on
 * record, which has the same result.
 */
export class RunLog {
  readonly #sink: EventSink;
  readonly #context: RunContext;
  readonly #tools: readonly ToolDef[];
  readonly #warn: Warn;
  readonly #clock: Clock;
  readonly #told = new Set<string>();
  #seq = 0;
  #lost = 0;
  #notStarted: unknown;

  constructor(sink: EventSink, context: RunContext, tools: readonly ToolDef[], warn: Warn, clock: Clock) {
    this.#clock = clock;
    this.#sink = sink;
    this.#context = context;
    this.#tools = tools;
    this.#warn = warn;
  }

  get lost(): number {
    return this.#lost;
  }

  get runId(): string {
    return this.#context.run_id;
  }

  /** The number of the last event that is stored for sure. 0: none is. */
  get last(): number {
    return this.#seq;
  }

  /** If the start cannot be stored, it is tried again before the next event. */
  start(): boolean {
    if (this.#seq > 0) return true;
    try {
      this.#append({ kind: "run_started", context: this.#context, tools: this.#tools });
      return true;
    } catch (error) {
      this.#notStarted = error;
      this.#tell("could not store the start of a run yet, and tries again before the next event", error);
      return false;
    }
  }

  record(body: Body): boolean {
    try {
      if (this.start()) {
        this.#append(body);
        return true;
      }
      this.lose(this.#notStarted);
    } catch (error) {
      this.lose(error);
    }
    return false;
  }

  end(outcome: RunEnded["outcome"], reason: string): void {
    // The start may still fail here, and count one more, but then there is nothing to read at all.
    this.record({ kind: "run_ended", outcome, lost_events: this.#lost, reason });
  }

  /** Count an event that could not even be made. */
  lose(why: unknown): void {
    this.#lost++;
    this.#tell("could not record an event, so this run cannot get a PASS", why);
  }

  #append(body: Body): void {
    const { org_id, project_id, run_id } = this.#context;
    const seq = this.#seq + 1;
    const event: Event = { schema_version: "plotarmor.event/v1", org_id, project_id, run_id, seq, at_ms: this.#clock.next(run_id), body };
    check("Event", event);
    const answer: unknown = this.#sink.append(event);
    if (typeof (answer as { then?: unknown } | null | undefined)?.then === "function") {
      // Nobody knows yet if it is stored. A failure of it must not end the program of the agent.
      Promise.resolve(answer).catch(() => {});
      throw new Invalid("the append of an EventSink must not be async");
    }
    this.#seq = seq;
  }

  /** Each thing once for a run. The text of an error may hold data, so only its kind is told. */
  #tell(what: string, why: unknown): void {
    if (this.#told.has(what)) return;
    this.#told.add(what);
    const code = codeOf(why);
    tell(this.#warn, `PlotArmor ${what}. Run ${this.#context.run_id}: ${why instanceof Invalid ? why.message : (code ?? errorName(why))}`);
  }
}

/** Such as ENOSPC. Anything else in this place may be data. */
function codeOf(error: unknown): string | null {
  try {
    const code = (error as { code?: unknown } | null)?.code;
    return typeof code === "string" && /^[A-Z0-9_]{1,40}$/.test(code) ? code : null;
  } catch {
    return null;
  }
}

/** A logger that fails must not stop the agent, also if it is async. The count in the record stays. */
export function tell(warn: Warn, text: string): void {
  try {
    const answer: unknown = warn(text);
    Promise.resolve(answer).catch(() => {});
  } catch {
    // See above.
  }
}
