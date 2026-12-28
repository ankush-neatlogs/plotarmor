import { execFileSync, spawn } from "node:child_process";
import { cpSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Report } from "../../src/lib/report.ts";
import { test as base } from "./app.ts";

const PLOTARMOR = process.env.PLOTARMOR ?? "../.venv/bin/plotarmor";

export type Assessed = { readonly directory: string; readonly report: Report; readonly text: string };
export type Shown = Assessed & { readonly address: string; readonly result: string };

const readAll = (directory: string): Assessed => ({
  directory, report: JSON.parse(readFileSync(join(directory, "report.json"), "utf8")), text: readFileSync(join(directory, "report.txt"), "utf8"),
});

/** `plotarmor assess`, once with the guard and once without. Exit code 1 means BLOCK, which is a result. */
function assess(home: string, guard: boolean): Assessed {
  const directory = join(home, guard ? "guard" : "observe");
  const args = ["assess", "--dir", directory, "--key", join(home, "key"), ...(guard ? ["--guard"] : [])];
  try {
    execFileSync(PLOTARMOR, args, { stdio: "ignore" });
  } catch (error) {
    if ((error as { status?: number }).status !== 1) throw error;
  }
  return readAll(directory);
}

/** `plotarmor show` on a free port. The caller stops it. */
async function show(assessed: Assessed) {
  const server = spawn(PLOTARMOR, ["show", assessed.directory], { stdio: ["ignore", "pipe", "inherit"], env: { ...process.env, PYTHONUNBUFFERED: "1" } });
  const address = await new Promise<string>((found, failed) => {
    server.stdout.on("data", (line) => { const match = /http:\/\/[^/\s]+/.exec(String(line)); if (match) found(match[0]); });
    server.on("exit", (code) => failed(new Error(`plotarmor show ended with ${code}`)));
  });
  const shown: Shown = { ...assessed, address, result: `${address}/results/${assessed.report.assessment.assessment_id}` };
  return { shown, stop: () => server.kill() };
}

type Made = { home: string; observe: Assessed; guard: Assessed };

export const test = base.extend<{ open: (change?: (directory: string) => void) => Promise<Shown> }, { made: Made; observe: Shown; guard: Shown }>({
  made: [async ({}, use) => {
    const home = mkdtempSync(join(tmpdir(), "plotarmor-web-"));
    await use({ home, observe: assess(home, false), guard: assess(home, true) });
    rmSync(home, { recursive: true });
  }, { scope: "worker" }],
  observe: [async ({ made }, use) => { const { shown, stop } = await show(made.observe); await use(shown); stop(); }, { scope: "worker" }],
  guard: [async ({ made }, use) => { const { shown, stop } = await show(made.guard); await use(shown); stop(); }, { scope: "worker" }],
  /** The guarded result in a copy that the test may change. */
  open: async ({ made }, use) => {
    const stops: (() => void)[] = [];
    await use(async (change) => {
      const directory = mkdtempSync(join(made.home, "copy-"));
      cpSync(made.guard.directory, directory, { recursive: true });
      change?.(directory);
      const { shown, stop } = await show({ ...made.guard, directory });
      stops.push(stop);
      return shown;
    });
    for (const stop of stops) stop();
  },
});
