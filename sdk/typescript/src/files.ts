// The events of each run in a file of its own: DIR/events/HASH.jsonl. `plotarmor.cli.records` reads it.
import {
  closeSync, constants, existsSync, fstatSync, ftruncateSync, mkdirSync, openSync, unlinkSync, writeFileSync, writeSync,
} from "node:fs";
import { join } from "node:path";

import { canonical, sha256 } from "./canonical.ts";
import { Invalid } from "./check.ts";
import type { Event } from "./contract.ts";

/**
 * Where events go. `append` returns when the event is stored for good, and throws if it is not. It
 * must refuse a second event with the same `run_id` and `seq`. It is not async: the event of a call
 * is stored before the call goes on, also for a tool that is not async.
 */
export interface EventSink {
  append(event: Event): void;
}

/**
 * Whole lines or none. An event that was appended survives the end of the process, but the last ones
 * may be lost with the power. The files hold what tools sent and received, so only their owner can
 * read them.
 */
export class EventFiles implements EventSink {
  readonly directory: string;

  constructor(directory: string) {
    this.directory = directory;
  }

  append(event: Event): void {
    const line = Buffer.from(`${canonical(event)}\n`);
    const path = this.path(event.run_id);
    const first = event.seq === 1;
    if (first) this.#prepare();
    // The first event makes the file, and fails if it is there: the run id belongs to another run.
    // Any later event fails if it is not there: without its start nobody can read the run.
    const mode = first ? constants.O_CREAT | constants.O_EXCL : 0;
    let file: number;
    try {
      file = openSync(path, constants.O_WRONLY | constants.O_APPEND | mode, 0o600);
    } catch (error) {
      throw (error as { code?: unknown }).code === "EEXIST" ? new Invalid("another run already has this id") : error;
    }
    try {
      const size = fstatSync(file).size;
      try {
        if (writeSync(file, line) !== line.length) throw new Error("the event was written in part");
      } catch (error) {
        // Half a line would make the whole run unreadable.
        ftruncateSync(file, size);
        if (first) unlinkSync(path);
        throw error;
      }
    } finally {
      closeSync(file);
    }
  }

  path(runId: string): string {
    // An id can be any text, so it never becomes a file name itself.
    return join(this.directory, "events", `${sha256(runId).slice(0, 40)}.jsonl`);
  }

  #prepare(): void {
    const isNew = !existsSync(this.directory);
    mkdirSync(join(this.directory, "events"), { recursive: true, mode: 0o700 });
    if (isNew) writeFileSync(join(this.directory, ".gitignore"), "*\n");
  }
}
