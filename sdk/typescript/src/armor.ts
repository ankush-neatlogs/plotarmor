// `Armor` wraps the tools of an agent and records its runs. README.md shows how.
import { canonical, sha256 } from "./canonical.ts";
import { check, Invalid } from "./check.ts";
import type { AgentVersion, Request, RunContext } from "./contract.ts";
import { EventFiles, type EventSink } from "./files.ts";
import { tell, type Warn } from "./log.ts";
import { isJson, payload } from "./payload.ts";
import { currentRun, newId, noteWrapped, outcomeOf, Run, type Setup } from "./run.ts";
import { Sampler, type Sampling } from "./sampling.ts";
import { describe, type Tool, type ToolSettings } from "./tool.ts";

/**
 * It is recorded with every run, so a change of the agent is found later. Of `prompt` and `config`
 * only a hash is recorded. What you leave out is not reported, and drift on it is `not_assessed`.
 */
export type Agent = {
  readonly name: string;
  readonly version: string;
  readonly model?: string;
  readonly provider?: string;
  readonly prompt?: string;
  /** Plain JSON, such as the temperature. Fields with a secret name are left out of the hash. */
  readonly config?: Readonly<Record<string, unknown>>;
};

export type ArmorSettings = {
  readonly agent: Agent;
  /** A folder, or a place of your own. */
  readonly events: string | EventSink;
  readonly organization?: string;
  readonly project?: string;
  /** "build" is a test before release. PlotArmor then reads the target system before and after a run. */
  readonly plane?: "build" | "production";
  readonly synthetic?: boolean;
  readonly certificate_id?: string;
  /** Which runs get receipts. Without it, all do. Events are never sampled. */
  readonly receipts?: Sampling;
  /** The longest time in milliseconds that a run waits for one `read_back`. */
  readonly read_timeout_ms?: number;
  /** Gets a line of text when something could not be recorded. By default it goes to stderr. */
  readonly warn?: Warn;
};

export type RunSettings = {
  /** The piece of work, such as the ticket. Use the same one when the work is started again. */
  readonly task_id?: string;
  /** What was asked for, from a source outside the agent. `count` is 1 if you leave it out. */
  readonly requests?: readonly (Pick<Request, "tool" | "fields"> & Partial<Request>)[];
  readonly run_id?: string;
  /** Whether to read the target system around the run. In production only if you say so. */
  readonly read_back?: boolean;
};

const wrapped = new WeakSet<object>(); // by any Armor

/**
 * Set up once for one version of an agent. Wrong settings throw here and in `tool`, while the program
 * starts. After that nothing that goes wrong in PlotArmor reaches the agent: it is counted in the
 * record, which then cannot give a PASS, and told to `warn`.
 */
export class Armor {
  readonly #setup: Setup;
  readonly #tools = new Map<string, Tool>();
  readonly #template: RunContext;
  readonly #told = new Set<string>();

  constructor(settings: ArmorSettings) {
    const { events, warn = console.warn, read_timeout_ms: readTimeoutMs = 5_000 } = settings;
    if (!(readTimeoutMs > 0)) throw new TypeError("read_timeout_ms must be above 0");
    this.#setup = {
      sink: typeof events === "string" ? new EventFiles(events) : events,
      tools: this.#tools, sampler: new Sampler(settings.receipts), warn, readTimeoutMs,
    };
    this.#template = {
      org_id: settings.organization ?? "local",
      project_id: settings.project ?? "default",
      run_id: "template",
      agent: agentVersion(settings.agent),
      plane: settings.plane ?? "production",
      mode: "observe", // this client records. It does not stop a repeated write
      task_id: null, parent_run_id: null, root_run_id: null, requests: null,
      certificate_id: settings.certificate_id ?? null,
      synthetic: settings.synthetic ?? false,
    };
    check("RunContext", this.#template);
  }

  /**
   * Wrap one tool: a function that takes an object with its arguments. It keeps its `this`, its further
   * arguments, what it returns and what it throws. If it returns a promise, or something else with a
   * `then`, the agent gets a promise with the same result.
   *
   * `any` in the type lets `({ order_id }) => ...` stand without types of its own.
   */
  tool<F extends (...args: any[]) => unknown>(settings: ToolSettings, execute: F): F {
    if (typeof execute !== "function") throw new TypeError("give the function that runs the tool");
    if (wrapped.has(execute)) throw new TypeError("this function is wrapped already, and would be recorded twice");
    const tool = describe(settings, execute.name);
    const { name } = tool.definition;
    const known = this.#tools.get(name);
    if (known && canonical(known.definition) !== canonical(tool.definition)) {
      throw new TypeError(`two different tools are called ${JSON.stringify(name)}. Give one of them another name`);
    }
    this.#tools.set(name, tool); // the new one: a test may wrap a tool again for a fresh fake system
    noteWrapped(this.#template, tool);
    const armor = this;
    const wrapper = function (this: unknown, ...args: unknown[]): unknown {
      const run = currentRun();
      const call = () => Reflect.apply(execute, this, args);
      return run ? run.call(tool, args, call, () => {}) : armor.#outside(tool, args, call);
    };
    Object.defineProperties(wrapper, { name: { value: execute.name || name }, length: { value: execute.length } });
    wrapped.add(wrapper);
    return wrapper as unknown as F;
  }

  /**
   * One run of the agent. It ends when `agent` does, with its result or its error. Inside another run
   * of the same project this is a sub-agent, which carries on the same work.
   */
  async run<T>(settings: RunSettings | undefined, agent: (run: Run) => T | PromiseLike<T>): Promise<T> {
    const [run, reads] = this.#open(settings);
    this.#tellUnknown();
    await run.start(reads);
    try {
      const result = await run.inside(() => agent(run));
      run.end("completed");
      return result;
    } catch (error) {
      run.end(...outcomeOf(error));
      throw error;
    } finally {
      if (reads && run.context.parent_run_id === null) await run.readEffects();
    }
  }

  /** The run, and whether to read the target system around it. */
  #open(settings: RunSettings | null | undefined): [Run, boolean] {
    const outer = currentRun();
    const { org_id, project_id } = this.#template;
    const parent = outer?.context.org_id === org_id && outer.context.project_id === project_id ? outer : null;
    const byDefault = this.#template.plane === "build";
    try {
      const given = settings ?? {}; // JavaScript may leave them out
      return [new Run(this.#setup, this.#context(given, parent), parent), given.read_back ?? byDefault];
    } catch (error) {
      // What the program said about this run is not valid. The agent runs, and the record says so.
      const run = new Run(this.#setup, this.#context({}, parent), parent);
      run.lose(error instanceof Invalid ? error : new Invalid("the settings of the run are not valid"));
      return [run, byDefault];
    }
  }

  #context(settings: RunSettings, parent: Run | null): RunContext {
    const above = parent?.context;
    const requests = settings.requests?.map(({ tool, fields, id, source, count }, i) => {
      const request = { id: id ?? `request-${i + 1}`, source: source ?? "the program", tool, fields, count: count ?? 1 };
      if (!isJson(fields)) throw new Invalid(`the fields of ${request.id} must be plain JSON`);
      return request;
    });
    if (requests && new Set(requests.map((request) => request.id)).size !== requests.length) {
      throw new Invalid("two requests have the same id");
    }
    const context: RunContext = {
      ...this.#template,
      run_id: settings.run_id ?? newId("run"),
      task_id: settings.task_id ?? above?.task_id ?? null,
      parent_run_id: above?.run_id ?? null,
      root_run_id: above ? (above.root_run_id ?? above.run_id) : null,
      requests: requests ?? above?.requests ?? null,
    };
    check("RunContext", context);
    if (above && [context.parent_run_id, context.root_run_id].includes(context.run_id)) {
      throw new Invalid("run_id is the one of the run around it");
    }
    return context;
  }

  /** With a misspelled name in the rule, a run that has to be checked would be sampled out. */
  #tellUnknown(): void {
    for (const name of this.#setup.sampler.risky) {
      if (this.#tools.has(name) || this.#told.has(`risk ${name}`)) continue;
      this.#told.add(`risk ${name}`);
      tell(this.#setup.warn, `receipts.high_risk_tools names ${name}, but armor.tool has not wrapped a tool of that name yet`);
    }
  }

  /** Nobody can say which work the call belongs to, so it is recorded as a run of its own. */
  #outside(tool: Tool, args: readonly unknown[], execute: () => unknown): unknown {
    const { name } = tool.definition;
    if (!this.#told.has(name)) {
      this.#told.add(name);
      tell(this.#setup.warn, `${name} was called outside a run, so it is recorded as a run of its own. Call the agent inside armor.run(...)`);
    }
    const run = new Run(this.#setup, this.#context({}, null), null);
    run.startNow();
    return run.call(tool, args, execute, (error) => {
      const [outcome, code] = error ? outcomeOf(error.thrown) : (["completed", ""] as const);
      run.end(outcome, `one call outside a run ${code}`.trim());
    });
  }
}

function agentVersion(agent: Agent): AgentVersion {
  if (agent.config !== undefined && !isJson(agent.config)) throw new TypeError("agent.config must be plain JSON");
  return {
    name: agent.name,
    version: agent.version,
    model: agent.model ?? null,
    provider: agent.provider ?? null,
    prompt_sha256: agent.prompt === undefined ? null : sha256(agent.prompt),
    // Without secrets: with the rest known, a hash lets someone try out a short one.
    config_sha256: agent.config === undefined ? null : configHash(agent.config),
  };
}

function configHash(config: Readonly<Record<string, unknown>>): string {
  const stored = payload(config);
  return stored.sha256 ?? sha256(canonical(stored.value));
}
