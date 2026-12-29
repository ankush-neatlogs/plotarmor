// The one writer of a run's events. Nothing in it throws: what goes wrong is counted and told.
import { check, Invalid } from "./check.ts";
import type { Event, RunContext, RunEnded, ToolDef } from "./contract.ts";
import type { EventSink } from "./files.ts";
import { errorName } from "./payload.ts";

export type Body = Event["body"];
export type Warn = (text: string) => void;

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
  #seq = 0;
  #lost = 0;
  #warned = false;

  constructor(sink: EventSink, context: RunContext, tools: readonly ToolDef[], warn: Warn) {
    this.#sink = sink;
    this.#context = context;
    this.#tools = tools;
    this.#warn = warn;
  }

  get lost(): number {
    return this.#lost;
  }

  /** If the start cannot be stored, it is tried again before the next event. */
  start(): boolean {
    if (this.#seq > 0) return true;
    try {
      this.#append({ kind: "run_started", context: this.#context, tools: this.#tools });
      return true;
    } catch (error) {
      this.#tell(error);
      return false;
    }
  }

  record(body: Body): boolean {
    try {
      if (this.start()) {
        this.#append(body);
        return true;
      }
      this.#lost++;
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
    this.#tell(why);
  }

  #append(body: Body): void {
    const { org_id, project_id, run_id } = this.#context;
    const seq = this.#seq + 1;
    const event: Event = { schema_version: "plotarmor.event/v1", org_id, project_id, run_id, seq, at_ms: Date.now(), body };
    check("Event", event);
    const answer: unknown = this.#sink.append(event);
    if (typeof (answer as { then?: unknown } | null | undefined)?.then === "function") {
      // Nobody knows yet if it is stored. A failure of it must not end the program of the agent.
      Promise.resolve(answer).catch(() => {});
      throw new Invalid("the append of an EventSink must not be async");
    }
    this.#seq = seq;
  }

  /** Once for each run. The text of an error may hold data, so only its kind is told. */
  #tell(why: unknown): void {
    if (this.#warned) return;
    this.#warned = true;
    const code = (why as { code?: unknown } | null)?.code;
    const what = why instanceof Invalid ? why.message : typeof code === "string" ? code : errorName(why);
    tell(this.#warn, `PlotArmor could not record an event of run ${this.#context.run_id}, so this run cannot get a PASS: ${what}`);
  }
}

export function tell(warn: Warn, text: string): void {
  try {
    warn(text);
  } catch {
    // A logger that fails must not stop the agent. The count in the record stays.
  }
}
